"""Cancellation and exception precedence during CLI provider shutdown."""
import asyncio

import pytest

from jev_factorio.main import _run_async_controller_lifecycle


class Controller:
    def __init__(self, run_error=None, close_error=None, wait_run=False):
        self.run_error = run_error
        self.close_error = close_error
        self.wait_run = wait_run
        self.run_entered = asyncio.Event()
        self.close_entered = asyncio.Event()
        self.release_close = asyncio.Event()
        self.close_calls = 0
        self.completed = False
        self.run_loop = None
        self.close_loop = None

    async def run_async(self, **options):
        self.run_loop = asyncio.get_running_loop()
        self.run_entered.set()
        if self.wait_run:
            await asyncio.Event().wait()
        if self.run_error:
            raise self.run_error
        return options

    async def aclose_async_provider(self):
        self.close_calls += 1
        self.close_loop = asyncio.get_running_loop()
        self.close_entered.set()
        await self.release_close.wait()
        self.completed = True
        if self.close_error:
            raise self.close_error


async def record_cancellation(controller, state, recorded, **options):
    try:
        return await _run_async_controller_lifecycle(controller, state, **options)
    except asyncio.CancelledError as error:
        recorded.append(error)
        raise


@pytest.mark.parametrize('cancel_run', [False, True])
def test_repeated_cancellation_waits_for_single_close(cancel_run):
    async def exercise():
        controller = Controller(wait_run=cancel_run)
        state = {'attempted': False}
        recorded = []
        task = asyncio.create_task(record_cancellation(controller, state, recorded))
        await asyncio.wait_for(controller.run_entered.wait(), 1)
        if cancel_run:
            task.cancel('run cancelled')
        await asyncio.wait_for(controller.close_entered.wait(), 1)
        for _ in range(2):
            task.cancel('cleanup cancelled')
            await asyncio.sleep(0)
            assert not task.done()
            assert not controller.completed
        controller.release_close.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(recorded) == 1
        assert recorded[0].args == (('run cancelled' if cancel_run else 'cleanup cancelled'),)
        assert controller.completed and controller.close_calls == 1
        assert controller.run_loop is controller.close_loop
        assert state['attempted']
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    asyncio.run(exercise())


@pytest.mark.parametrize('run_failure,cancel_cleanup', [(False, False), (True, False), (True, True), (False, True)])
def test_failure_precedence_and_close_diagnostics(run_failure, cancel_cleanup):
    async def exercise():
        run_error = ValueError('run failed') if run_failure else None
        close_error = RuntimeError('close failed')
        controller = Controller(run_error=run_error, close_error=close_error)
        recorded = []
        task = asyncio.create_task(record_cancellation(controller, {'attempted': False}, recorded))
        await asyncio.wait_for(controller.close_entered.wait(), 1)
        if cancel_cleanup:
            task.cancel('cleanup cancelled')
            await asyncio.sleep(0)
            assert not task.done()
        controller.release_close.set()
        expected = ValueError if run_failure else (asyncio.CancelledError if cancel_cleanup else RuntimeError)
        with pytest.raises(expected) as caught:
            await task
        if run_failure:
            assert caught.value is run_error
        if run_failure:
            assert caught.value.__cause__ is close_error
        elif cancel_cleanup:
            assert len(recorded) == 1
            assert recorded[0].args == ('cleanup cancelled',)
            assert recorded[0].__cause__ is close_error
        else:
            assert caught.value is close_error
        assert controller.completed and controller.close_calls == 1
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    asyncio.run(exercise())


def test_success_returns_result_after_close():
    async def exercise():
        controller = Controller()
        task = asyncio.create_task(_run_async_controller_lifecycle(controller, {'attempted': False}, steps=3))
        await asyncio.wait_for(controller.close_entered.wait(), 1)
        assert not task.done()
        controller.release_close.set()
        assert await task == {'steps': 3}
        assert controller.completed and controller.close_calls == 1
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    asyncio.run(exercise())


def test_cancelled_run_retains_close_failure_as_cause():
    async def exercise():
        close_error = RuntimeError('close failed')
        controller = Controller(wait_run=True, close_error=close_error)
        recorded = []
        task = asyncio.create_task(record_cancellation(controller, {'attempted': False}, recorded))
        await asyncio.wait_for(controller.run_entered.wait(), 1)
        task.cancel('run cancelled')
        await asyncio.wait_for(controller.close_entered.wait(), 1)
        task.cancel('cleanup cancelled')
        await asyncio.sleep(0)
        assert not task.done()
        controller.release_close.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(recorded) == 1
        assert recorded[0].args == ('run cancelled',)
        assert recorded[0].__cause__ is close_error
        assert controller.completed and controller.close_calls == 1
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    asyncio.run(exercise())


def test_recorded_cancellation_survives_replaced_task_exception():
    async def exercise():
        close_error = RuntimeError('close failed')
        controller = Controller(wait_run=True, close_error=close_error)
        recorded = []
        task = asyncio.create_task(record_cancellation(controller, {'attempted': False}, recorded))
        await asyncio.wait_for(controller.run_entered.wait(), 1)
        task.cancel('run cancelled')
        await asyncio.wait_for(controller.close_entered.wait(), 1)
        controller.release_close.set()

        # Model Python 3.10 replacing the exception at the task boundary.
        async def await_with_replaced_exception():
            try:
                await task
            except asyncio.CancelledError:
                raise asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError) as caught:
            await await_with_replaced_exception()
        assert caught.value.args == ()
        assert caught.value.__cause__ is None
        assert isinstance(caught.value.__context__, asyncio.CancelledError)
        assert len(recorded) == 1
        assert recorded[0].args == ('run cancelled',)
        assert recorded[0].__cause__ is close_error

    asyncio.run(exercise())
