"""Unit tests for coloured-text span parsing in web/core/textColors.js."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "web"
TEXT_COLORS_URL = (WEB / "core" / "textColors.js").as_uri()
NODE = shutil.which("node")

SCRIPT = """
import { colorize, DEFAULT_TEXT_COLORS } from %s;

function extract(text, extraRules = []) {
  const rules = [...DEFAULT_TEXT_COLORS, ...extraRules];
  const res = colorize(text, rules);
  if (typeof res === "string") return [{ kind: "text", value: res }];
  return res.map((part) => {
    if (typeof part === "string") return { kind: "text", value: part };
    return { kind: "mark", value: part.props.children };
  });
}

const cases = JSON.parse(process.argv[1]);
const out = cases.map((c) => extract(c.text, c.extra || []));
console.log(JSON.stringify(out));
""" % json.dumps(TEXT_COLORS_URL)


@pytest.mark.skipif(NODE is None, reason="Node.js is required to execute ES module textColors.js")
def test_colorize_handles_inner_and_nested_asymmetric_quotes() -> None:
    cases = [
        {"text": "«текст» текст»"},
        {"text": "<текст> текст>", "extra": [{"open": "<", "close": ">", "color": "", "on": True}]},
        {"text": "«текст» текст» ещё»"},
        {"text": "«первый» и «второй»"},
        {"text": "«первый» хвост» — «второй»"},
        {"text": "«внешний «внутренний» конец»"},
        {"text": "«первый»\nхвост»"},
        {"text": '"привет" пока"'},
        {"text": "без меток"},
    ]
    proc = subprocess.run(
        [NODE, "--input-type=module", "-e", SCRIPT, json.dumps(cases)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    results = json.loads(proc.stdout)

    assert results[0] == [{"kind": "mark", "value": "«текст» текст»"}]
    assert results[1] == [{"kind": "mark", "value": "<текст> текст>"}]
    assert results[2] == [{"kind": "mark", "value": "«текст» текст» ещё»"}]
    assert results[3] == [
        {"kind": "mark", "value": "«первый»"},
        {"kind": "text", "value": " и "},
        {"kind": "mark", "value": "«второй»"},
    ]
    assert results[4] == [
        {"kind": "mark", "value": "«первый» хвост»"},
        {"kind": "text", "value": " — "},
        {"kind": "mark", "value": "«второй»"},
    ]
    assert results[5] == [{"kind": "mark", "value": "«внешний «внутренний» конец»"}]
    assert results[6] == [
        {"kind": "mark", "value": "«первый»"},
        {"kind": "text", "value": "\nхвост»"},
    ]
    assert results[7] == [
        {"kind": "mark", "value": '"привет"'},
        {"kind": "text", "value": ' пока"'},
    ]
    assert results[8] == [{"kind": "text", "value": "без меток"}]
