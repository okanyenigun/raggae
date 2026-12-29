"""The coordinator takes a plain path and password, and forwards them to the checks."""

import pytest

from raggae.documents.shared.artifacts import Artifact


@pytest.mark.parametrize("password", [None, "", " correct secret "])
@pytest.mark.parametrize("as_string", [False, True])
def test_the_path_and_password_reach_all_format_checks(inspector_factory, missing_path, password, as_string):
    assembly = inspector_factory()
    path = str(missing_path) if as_string else missing_path
    report = assembly.inspector.validate(path, submitted_filename="uploaded.pdf", password=password)
    assert assembly.calls[0][2] == {"filename": "uploaded.pdf"}
    assert all(call[1] == (missing_path, "pdf", password) for call in assembly.calls[3:])
    assert " correct secret " not in repr(report)


def test_an_artifact_or_bytes_are_rejected_without_running_checks(inspector_factory, missing_path):
    assembly = inspector_factory()
    for source in (Artifact(path=missing_path), b"pdf"):
        with pytest.raises(TypeError, match="path must be a Path or str"):
            assembly.inspector.validate(source)
    assert assembly.calls == []
