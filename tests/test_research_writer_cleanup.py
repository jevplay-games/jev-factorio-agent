import os

import pytest

from jev_factorio import research_log as log


@pytest.fixture(params=[False, pytest.param(True, marks=pytest.mark.skipif(
    os.name == "nt", reason="bound directory descriptors require POSIX"))], ids=["ordinary", "bound"])
def writer(tmp_path, request):
    parent = tmp_path / "parent"
    parent.mkdir()
    environment = {}
    if request.param:
        fd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        environment[log.RESEARCH_ROOT_FD_ENV] = str(fd)
    sink = log.ResearchLog(parent / "run", log.RunConfiguration("mock", "hierarchical", "deterministic"),
                           environ=environment, repo_dir=tmp_path)
    yield sink
    sink.close()


class CloseStream:
    def __init__(self, stream, failure, calls):
        self.stream = stream
        self.failure = failure
        self.calls = calls

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def close(self):
        self.calls.append("stream")
        self.stream.close()
        if self.failure:
            raise self.failure


def inject_cleanup(writer, monkeypatch, stream_error=None, directory_error=None):
    calls = []
    writer._stream = CloseStream(writer._stream, stream_error, calls)
    directory_fd = writer._directory_fd
    real_close = os.close

    def close(fd):
        if directory_fd is not None and fd == directory_fd:
            calls.append("directory")
            real_close(fd)
            if directory_error:
                raise directory_error
        else:
            real_close(fd)

    monkeypatch.setattr(log.os, "close", close)
    return calls


def assert_closed(writer, calls):
    expected = ["stream"] + (["directory"] if writer._was_bound else [])
    assert calls == expected
    writer.close()
    assert calls == expected
    with pytest.raises(RuntimeError, match="closed|failed|sealed"):
        writer.emit("observation", {})


@pytest.mark.parametrize("stream_fails,directory_fails", [(False, False), (True, False),
                                                            (False, True), (True, True)])
@pytest.mark.parametrize("operation", ["close", "finish", "context"])
def test_cleanup_failures(writer, monkeypatch, stream_fails, directory_fails, operation):
    writer._was_bound = writer._directory_fd is not None
    if directory_fails and not writer._was_bound:
        pytest.skip("ordinary runs have no owned directory descriptor")
    stream_error = OSError("stream close") if stream_fails else None
    directory_error = OSError("directory close") if directory_fails else None
    calls = inject_cleanup(writer, monkeypatch, stream_error, directory_error)
    expected_error = stream_error or directory_error

    def run():
        if operation == "close":
            writer.close()
        elif operation == "finish":
            writer.finish()
        else:
            with writer:
                pass

    if expected_error:
        with pytest.raises(OSError) as caught:
            run()
        assert caught.value is expected_error
    else:
        run()
    assert_closed(writer, calls)
    if operation == "close":
        with pytest.raises(ValueError, match="incomplete|unsealed"):
            log.verify_run(writer.run_dir)
        assert log.verify_run(writer.run_dir, allow_incomplete=True)["complete"] is False
    else:
        assert log.verify_run(writer.run_dir)["complete"] is True


@pytest.mark.parametrize("stage", ["seal", "append"])
@pytest.mark.parametrize("operation", ["finish", "context"])
@pytest.mark.parametrize("stream_fails,directory_fails", [(False, False), (True, False),
                                                            (False, True), (True, True)])
def test_persistence_failure_wins_over_cleanup(writer, monkeypatch, stage, operation,
                                               stream_fails, directory_fails):
    writer._was_bound = writer._directory_fd is not None
    if directory_fails and not writer._was_bound:
        pytest.skip("ordinary runs have no owned directory descriptor")
    primary = OSError("persistence failure")
    stream_error = OSError("stream close") if stream_fails else None
    directory_error = OSError("directory close") if directory_fails else None
    calls = inject_cleanup(writer, monkeypatch, stream_error, directory_error)

    def fail(*args, **kwargs):
        raise primary

    if stage == "seal":
        monkeypatch.setattr(log, "_write_document_at" if writer._was_bound else "_write_document", fail)
    else:
        monkeypatch.setattr(log, "_write_durable", fail)
    with pytest.raises(OSError) as caught:
        if operation == "finish":
            writer.finish()
        else:
            with writer:
                pass
    assert caught.value is primary
    assert_closed(writer, calls)
    with pytest.raises(ValueError, match="incomplete|unsealed"):
        log.verify_run(writer.run_dir)
    assert log.verify_run(writer.run_dir, allow_incomplete=True)["complete"] is False


@pytest.mark.parametrize("body_error", [ValueError("body"), KeyboardInterrupt()])
def test_context_body_error_still_seals_and_releases(writer, monkeypatch, body_error):
    writer._was_bound = writer._directory_fd is not None
    calls = inject_cleanup(writer, monkeypatch)
    with pytest.raises(type(body_error)) as caught:
        with writer:
            raise body_error
    assert caught.value is body_error
    assert_closed(writer, calls)
    result = log.verify_run(writer.run_dir)
    assert result["complete"] is True
    assert result["outcome"] == ("interrupted" if isinstance(body_error, KeyboardInterrupt) else "error")


def test_close_does_not_retry_reused_directory_descriptor(writer, monkeypatch, tmp_path):
    if writer._directory_fd is None:
        pytest.skip("ordinary runs have no owned directory descriptor")
    fd = writer._directory_fd
    error = OSError("directory close")
    calls = inject_cleanup(writer, monkeypatch, directory_error=error)
    with pytest.raises(OSError) as caught:
        writer.close()
    assert caught.value is error
    replacement = os.open(tmp_path, os.O_RDONLY)
    try:
        if replacement != fd:
            os.dup2(replacement, fd)
        writer.close()
        os.fstat(fd)
        assert calls == ["stream", "directory"]
    finally:
        # The replacement is no longer owned by the writer or the injected closer.
        monkeypatch.undo()
        os.close(replacement)
        if replacement != fd:
            os.close(fd)
