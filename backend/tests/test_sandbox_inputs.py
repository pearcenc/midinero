from __future__ import annotations

import pytest

from app.sandbox_inputs import (
    INPUT_DIRECTORY,
    InputFileMetadata,
    is_input_path,
    new_input_filename,
    validate_input_path,
)


@pytest.mark.parametrize("kind", ["ledger", "recurring", "forecast"])
def test_generated_input_filenames_are_unique_and_valid(kind: str) -> None:
    names = {new_input_filename(kind) for _ in range(10)}
    assert len(names) == 10
    for name in names:
        validate_input_path(f"{INPUT_DIRECTORY}/{name}")


def test_input_paths_reject_unreserved_or_model_chosen_names() -> None:
    for path in ("/workspace/file.jsonl", f"{INPUT_DIRECTORY}/ledger_named.jsonl"):
        with pytest.raises(ValueError, match="invalid sandbox input path"):
            validate_input_path(path)


def test_input_metadata_is_basic_transport_information() -> None:
    value = InputFileMetadata(
        path=f"{INPUT_DIRECTORY}/ledger_{'a' * 32}.jsonl",
        row_count=2,
        byte_count=42,
        sha256="b" * 64,
    )
    assert value.model_dump() == {
        "path": f"{INPUT_DIRECTORY}/ledger_{'a' * 32}.jsonl",
        "row_count": 2,
        "byte_count": 42,
        "sha256": "b" * 64,
        "media_type": "application/x-ndjson",
        "encoding": "utf-8",
        "queue_wait_ms": 0,
        "upload_ms": 0,
    }


def test_published_inputs_are_recognized_by_path() -> None:
    assert is_input_path(f"{INPUT_DIRECTORY}/forecast_{'c' * 32}.jsonl") is True
    for path in ("/workspace/notes.jsonl", f"{INPUT_DIRECTORY}/forecast.jsonl", ""):
        assert is_input_path(path) is False
