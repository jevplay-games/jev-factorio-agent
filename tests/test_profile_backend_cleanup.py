"""Restoration of profiling references across installation and execution failures."""
from types import SimpleNamespace

import pytest

from jev_factorio.observation import ObservationProfile, ProfiledRcon, profile_backend


class Client:
    def __init__(self):
        self.error = None
        self.calls = 0

    def send_command(self, command):
        self.calls += 1
        if self.error:
            raise self.error
        return 'ok'


class Holder:
    def __init__(self, client):
        self._client = client
        self.fail_install = None
        self.fail_restore = None
        self.restores = 0

    @property
    def rcon_client(self):
        return self._client

    @rcon_client.setter
    def rcon_client(self, value):
        if isinstance(value, ProfiledRcon):
            if self.fail_install:
                raise self.fail_install
        else:
            self.restores += 1
            if self.fail_restore:
                raise self.fail_restore
        self._client = value


def setup(shared=True):
    client = Client()
    instance = Holder(client)
    manager = Holder(client if shared else Client())
    instance.lua_script_manager = manager
    previous = object()
    backend = SimpleNamespace(_instance=instance, _observation_profile=previous,
                              last_observation_profile=None)
    return backend, instance, manager, client, previous


def healthy_observation(backend, instance, manager, client, previous):
    with profile_backend(backend) as profile:
        assert instance.rcon_client.send_command('hello') == 'ok'
        assert manager.rcon_client.send_command('hello') == 'ok'
    assert backend._observation_profile is previous
    assert instance.rcon_client is client
    assert manager.rcon_client is client
    assert backend.last_observation_profile['calls']['other']['count'] == 2
    assert profile.calls['other']['count'] == 2


def test_first_observation_without_an_existing_profile():
    client = Client()
    manager = Holder(client)
    instance = SimpleNamespace(rcon_client=client, lua_script_manager=manager)
    backend = SimpleNamespace(_instance=instance)
    healthy_observation(backend, instance, manager, client, None)


def test_manager_install_failure_restores_instance_and_next_observation():
    backend, instance, manager, client, previous = setup()
    error = RuntimeError('install')
    manager.fail_install = error
    with pytest.raises(RuntimeError) as caught:
        with profile_backend(backend):
            pytest.fail('must not enter')
    assert caught.value is error
    assert instance.rcon_client is client
    assert manager.rcon_client is client
    assert backend._observation_profile is previous
    manager.fail_install = None
    healthy_observation(backend, instance, manager, client, previous)


@pytest.mark.parametrize('broken', ['instance', 'manager'])
def test_restoration_failure_does_not_prevent_other_cleanup(broken):
    backend, instance, manager, client, previous = setup()
    target = instance if broken == 'instance' else manager
    other = manager if broken == 'instance' else instance
    error = RuntimeError('restore')
    target.fail_restore = error
    with pytest.raises(RuntimeError) as caught:
        with profile_backend(backend):
            instance.rcon_client.send_command('hello')
    assert caught.value is error
    assert isinstance(target.rcon_client, ProfiledRcon)
    assert other.rcon_client is client
    assert backend._observation_profile is previous
    assert backend.last_observation_profile['calls']['other']['count'] == 1
    target.fail_restore = None
    target.rcon_client = client
    healthy_observation(backend, instance, manager, client, previous)


def test_native_failure_survives_restoration_and_summary_failures(monkeypatch):
    backend, instance, manager, client, previous = setup()
    native_error = ValueError('native')
    client.error = native_error
    manager.fail_restore = RuntimeError('restore')
    summary_error = RuntimeError('summary')
    original_summary = ObservationProfile.summary
    def fail_summary(self):
        raise summary_error
    monkeypatch.setattr(ObservationProfile, 'summary', fail_summary)
    with pytest.raises(ValueError) as caught:
        with profile_backend(backend):
            instance.rcon_client.send_command('hello')
    assert caught.value is native_error
    assert instance.rcon_client is client
    assert isinstance(manager.rcon_client, ProfiledRcon)
    assert backend._observation_profile is previous
    manager.fail_restore = None
    manager.rcon_client = client
    client.error = None
    monkeypatch.setattr(ObservationProfile, 'summary', original_summary)
    healthy_observation(backend, instance, manager, client, previous)


def test_independent_manager_is_not_replaced():
    backend, instance, manager, client, previous = setup(shared=False)
    independent = manager.rcon_client
    with profile_backend(backend):
        assert manager.rcon_client is independent
        instance.rcon_client.send_command('hello')
        manager.rcon_client.send_command('hello')
    assert manager.rcon_client is independent
    assert manager.restores == 0
    assert instance.rcon_client is client
    assert backend._observation_profile is previous
    assert backend.last_observation_profile['calls']['other']['count'] == 1


def test_failed_profile_install_restores_both_clients():
    backend, instance, manager, client, previous = setup()
    error = RuntimeError('profile install')

    class Backend:
        _instance = instance
        last_observation_profile = None
        _active = previous

        @property
        def _observation_profile(self):
            return self._active

        @_observation_profile.setter
        def _observation_profile(self, value):
            if isinstance(value, ObservationProfile):
                raise error
            self._active = value

    backend = Backend()
    with pytest.raises(RuntimeError) as caught:
        with profile_backend(backend):
            pytest.fail('must not enter')
    assert caught.value is error
    assert instance.rcon_client is client
    assert manager.rcon_client is client
    assert backend._observation_profile is previous


def test_summary_failure_propagates_after_restoration(monkeypatch):
    backend, instance, manager, client, previous = setup()
    error = RuntimeError('summary')
    def fail_summary(self):
        raise error
    monkeypatch.setattr(ObservationProfile, 'summary', fail_summary)
    with pytest.raises(RuntimeError) as caught:
        with profile_backend(backend):
            instance.rcon_client.send_command('hello')
    assert caught.value is error
    assert instance.rcon_client is client
    assert manager.rcon_client is client
    assert backend._observation_profile is previous


def test_nested_profiles_restore_outer_references():
    backend, instance, manager, client, previous = setup()
    with profile_backend(backend) as outer:
        wrapper = instance.rcon_client
        with profile_backend(backend) as inner:
            instance.rcon_client.send_command('hello')
            assert backend._observation_profile is inner
        assert instance.rcon_client is wrapper
        assert manager.rcon_client is wrapper
        assert backend._observation_profile is outer
    assert backend._observation_profile is previous
    assert instance.rcon_client is client
    assert manager.rcon_client is client
    assert outer.calls['other']['count'] == 1


def test_cleanup_error_propagates_inside_an_unrelated_exception_handler():
    backend, instance, manager, client, previous = setup()
    error = RuntimeError('restore')
    instance.fail_restore = error
    try:
        raise ValueError('already handled')
    except ValueError:
        with pytest.raises(RuntimeError) as caught:
            with profile_backend(backend):
                pass
    assert caught.value is error
    assert manager.rcon_client is client
    assert backend._observation_profile is previous
