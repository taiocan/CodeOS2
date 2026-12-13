"""Append independent results bound to the exact verification inputs and evidence."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from . import journal


def evidence_digest(directory):
    """Hash sorted relative paths and file contents with unambiguous framing."""
    digest = hashlib.sha256()
    try:
        root = Path(directory)
        if not root.is_dir() or root.is_symlink():
            raise ValueError("Expected an evidence directory")
        files = sorted((file for file in root.rglob("*") if stat.S_ISREG(file.lstat().st_mode)),
                       key=lambda file: file.relative_to(root).as_posix())
        if not files:
            raise ValueError("Evidence directory must contain a regular file")
        for file in files:
            name = os.fsencode(file.relative_to(root).as_posix())
            digest.update(len(name).to_bytes(8, "big"))
            digest.update(name)
            with file.open("rb") as stream:
                size = os.fstat(stream.fileno()).st_size
                digest.update(size.to_bytes(8, "big"))
                for chunk in iter(lambda: stream.read(65536), b""):
                    digest.update(chunk)
    except (OSError, TypeError) as error:
        raise ValueError("Cannot read the evidence directory") from error
    return digest.hexdigest()


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def record_result(candidate=None, outcome=None, *, baseline=None, checks=None, environment=None,
                  evidence_directory=None, corrects=None):
    for label, value in (("candidate", candidate), ("baseline", baseline)):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
            raise ValueError(f"Expected a full lowercase {label} SHA")
    statuses = {"pass": "Verified", "fail": "Rejected", "inconclusive": "Inconclusive"}
    if not isinstance(outcome, str) or outcome not in statuses:
        raise ValueError("Invalid verification outcome")
    if not _text(checks):
        raise ValueError("Expected a checks digest")
    if not isinstance(environment, dict) or not _text(environment.get("mode")):
        raise ValueError("Expected a verification mode and runtimes")
    runtimes = environment.get("runtimes")
    if not ((isinstance(runtimes, dict) and runtimes and all(_text(k) and _text(v) for k, v in runtimes.items()))
            or (isinstance(runtimes, (list, tuple)) and runtimes and all(map(_text, runtimes)))):
        raise ValueError("Expected named verification runtimes")
    try:
        json.dumps(environment, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as error:
        raise ValueError("Invalid verification environment") from error
    if corrects is not None and not (isinstance(corrects, list) and corrects and all(map(_text, corrects))):
        raise ValueError("Expected a non-empty list of corrected verdicts and their checks")
    journal.record("trust", source="Independent verification", candidate=candidate, baseline=baseline,
                   verdict=outcome, status=statuses[outcome], checks=checks, environment=environment,
                   evidence=evidence_digest(evidence_directory),
                   **({"corrects": corrects} if corrects is not None else {}))
