"""Steg 10b-klienten mot husets panel (kort t_5f649950).

Binder: modellen som bes om (gpt-6-luna), verifiseringen av API-ekkoet,
at UNAVAILABLE fortsatt er utfallet for alt som ikke er en verifisert dom,
at den nøytrale prompten ikke bærer første vurderers dom, og at en fet dom
(`**VERDICT: BLOCK**`, slik gpt-6-luna skriver den) leses fra første linje.

Ingen test går på nett: `urllib.request.urlopen` erstattes.
"""
from __future__ import annotations

import io
import json
import os
import urllib.error

import pytest

import agent.second_opinion_client as c
from agent.second_opinion import ChangeUnderReview, SecondOpinionStatus

DIFF = "diff --git a/x.py b/x.py\n+print('hei')\n"


def _change(**kw):
    base = dict(diff_id="faber/t_x", reviewer="r", verdict="pass", confidence=0.61,
                changed_files=1, changed_lines=1, landing_set=("x.py",),
                bl_ref="t_x", summary="liten endring")
    base.update(kw)
    return ChangeUnderReview(**base)


class _Resp:
    def __init__(self, body: dict):
        self._b = json.dumps(body).encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def key_file(tmp_path, monkeypatch):
    p = tmp_path / "openai.env"
    p.write_text("OPENAI_API_KEY=sk-test-dummy\n")
    os.chmod(p, 0o600)
    monkeypatch.setattr(c, "_KEY_FILE", str(p))
    return p


@pytest.fixture
def api(monkeypatch, key_file):
    """Fanger forespørslene og svarer med det testen legger i `svar`."""
    calls = []
    state = {"svar": []}

    def fake_urlopen(req, timeout=None):
        calls.append({"url": req.full_url, "headers": dict(req.header_items()),
                      "payload": json.loads(req.data.decode())})
        nxt = state["svar"].pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return _Resp(nxt)

    monkeypatch.setattr(c.urllib.request, "urlopen", fake_urlopen)
    return calls, state


def _ok(text, model="gpt-6-luna"):
    return {"model": model, "choices": [{"message": {"content": text},
                                         "finish_reason": "stop"}]}


def _http(code, message):
    body = json.dumps({"error": {"message": message}}).encode()
    return urllib.error.HTTPError(c._API_URL, code, "err", {}, io.BytesIO(body))


def _run():
    return c.fetch_second_opinion(_change(), trigger_reasons=("confidence_low:0.61",),
                                  diff_text=DIFF)


# ---- Modell og rute ---------------------------------------------------------

def test_asks_house_panel_model_on_openai():
    assert c._MODEL == "gpt-6-luna"
    assert c._API_URL == "https://api.openai.com/v1/chat/completions"
    assert c._KEY_FILE.endswith("/.config/faber/openai.env")


def test_request_carries_model_and_bearer_key(api):
    calls, state = api
    state["svar"].append(_ok("VERDICT: PASS\n- ok"))
    out = _run()
    assert out.status is SecondOpinionStatus.AGREE
    assert out.reviewer_model == "gpt-6-luna"
    (call,) = calls
    assert call["url"] == c._API_URL
    assert call["payload"]["model"] == "gpt-6-luna"
    assert call["payload"]["max_completion_tokens"] == c._MAX_TOKENS
    assert call["headers"]["Authorization"] == "Bearer sk-test-dummy"


def test_falls_back_to_max_tokens_only_when_api_says_so(api):
    calls, state = api
    state["svar"] += [_http(400, "Unsupported parameter: 'max_completion_tokens'"),
                      _ok("VERDICT: PASS")]
    assert _run().status is SecondOpinionStatus.AGREE
    assert "max_tokens" in calls[1]["payload"]
    assert "max_completion_tokens" not in calls[1]["payload"]


def test_other_400_is_not_retried_and_is_unavailable(api):
    calls, state = api
    state["svar"] += [_http(400, "The model `gpt-6-luna` does not exist"),
                      _ok("VERDICT: PASS")]
    out = _run()
    assert out.status is SecondOpinionStatus.UNAVAILABLE
    assert "does not exist" in out.reasons[0]
    assert len(calls) == 1


# ---- Verifisering -------------------------------------------------------------

@pytest.mark.parametrize("echo", ["gpt-6-luna", "gpt-6-luna-2026-11-20"])
def test_echo_of_requested_model_is_verified(echo):
    assert c._model_verified("gpt-6-luna", echo)


@pytest.mark.parametrize("echo", ["", "gpt-5.6-luna", "gpt-6-luna-mini",
                                  "gpt-6-luna-2026-11", "claude-opus-5",
                                  "xgpt-6-luna", "gpt-6-luna-2026-11-20x"])
def test_other_echo_is_not_verified(echo):
    assert not c._model_verified("gpt-6-luna", echo)


def test_answer_from_other_model_is_unavailable(api):
    _, state = api
    state["svar"].append(_ok("VERDICT: PASS", model="gpt-5.6-luna"))
    out = _run()
    assert out.status is SecondOpinionStatus.UNAVAILABLE
    assert "model not verified" in out.reasons[0]
    assert out.reviewer_model == ""


@pytest.mark.parametrize("svar", [
    [],
    "tekst",
    {"model": "gpt-6-luna", "choices": {"0": {"message": {"content": "VERDICT: PASS"}}}},
    {"model": "gpt-6-luna", "choices": ["VERDICT: PASS"]},
    {"model": "gpt-6-luna", "choices": []},
    {"model": "gpt-6-luna", "choices": [{"message": "VERDICT: PASS"}]},
    {"model": "gpt-6-luna", "choices": [{"message": {"content": ["VERDICT: PASS"]}}]},
    {"model": ["gpt-6-luna"], "choices": [{"message": {"content": "VERDICT: PASS"}}]},
])
def test_malformed_answer_is_unavailable_not_exception(api, svar):
    _, state = api
    state["svar"].append(svar)
    out = _run()
    assert out.status is SecondOpinionStatus.UNAVAILABLE


def test_answer_without_echo_is_unavailable(api):
    _, state = api
    state["svar"].append({"choices": [{"message": {"content": "VERDICT: PASS"}}]})
    assert _run().status is SecondOpinionStatus.UNAVAILABLE


# ---- UNAVAILABLE blokkerer fortsatt -------------------------------------------

def test_credit_or_http_error_is_unavailable(api):
    _, state = api
    state["svar"].append(_http(429, "You exceeded your current quota"))
    out = _run()
    assert out.status is SecondOpinionStatus.UNAVAILABLE
    assert "HTTP 429" in out.reasons[0] and "quota" in out.reasons[0]


def test_network_error_is_unavailable(api):
    _, state = api
    state["svar"].append(urllib.error.URLError("dns"))
    assert _run().status is SecondOpinionStatus.UNAVAILABLE


def test_empty_answer_is_unavailable(api):
    _, state = api
    state["svar"].append(_ok(""))
    assert _run().status is SecondOpinionStatus.UNAVAILABLE


def test_unparseable_answer_is_unavailable(api):
    _, state = api
    state["svar"].append(_ok("Jeg synes dette ser greit ut.\nVERDICT: PASS"))
    assert _run().status is SecondOpinionStatus.UNAVAILABLE


def test_missing_key_file_is_unavailable(monkeypatch, tmp_path):
    monkeypatch.setattr(c, "_KEY_FILE", str(tmp_path / "finnes-ikke.env"))
    out = _run()
    assert out.status is SecondOpinionStatus.UNAVAILABLE
    assert out.reasons[0].startswith("key unavailable")


def test_key_file_with_loose_mode_is_unavailable(key_file):
    os.chmod(key_file, 0o644)
    out = _run()
    assert out.status is SecondOpinionStatus.UNAVAILABLE
    assert "0600" in out.reasons[0]


def test_old_anthropic_key_name_is_not_accepted(key_file):
    key_file.write_text("ANTHROPIC_API_KEY=sk-ant-old\n")
    os.chmod(key_file, 0o600)
    assert _run().status is SecondOpinionStatus.UNAVAILABLE


def test_unavailable_outcome_blocks_in_resolution(api):
    from agent.second_opinion import resolve_disagreement
    _, state = api
    state["svar"].append(_ok("VERDICT: PASS", model="gpt-5.6-luna"))
    change = _change()
    out = c.fetch_second_opinion(change, trigger_reasons=("x",), diff_text=DIFF)
    assert not resolve_disagreement(change=change, opinion=out).allow


# ---- Nøytral prompt -------------------------------------------------------------

def test_prompt_sent_does_not_carry_first_verdict_or_confidence(api):
    calls, state = api
    state["svar"].append(_ok("VERDICT: BLOCK\n- grunn"))
    c.fetch_second_opinion(_change(verdict="pass", confidence=0.61),
                           trigger_reasons=("confidence_low:0.61",), diff_text=DIFF)
    prompt = calls[0]["payload"]["messages"][0]["content"]
    assert "0.61" not in prompt.replace("confidence_low:0.61", "")
    assert "===DIFF-START===" in prompt and DIFF in prompt
    assert "VERDICT: PASS' eller 'VERDICT: BLOCK'" in prompt


# ---- Fet dom (gpt-6-luna) --------------------------------------------------------

@pytest.mark.parametrize("first,want", [
    ("**VERDICT: BLOCK**", "block"),
    ("**VERDICT: PASS**", "pass"),
    ("**VERDICT:** BLOCK", "block"),
    ("__VERDICT: PASS__", "pass"),
    ("`VERDICT: BLOCK`", "block"),
    ("## VERDICT: PASS", "pass"),
    ("verdict: pass", "pass"),
])
def test_decorated_first_line_is_read(first, want):
    v, reasons = c._parse_verdict(first + "\n- begrunnelse")
    assert v == want
    assert reasons == ("- begrunnelse",)


def test_bold_block_end_to_end_is_dissent(api):
    _, state = api
    state["svar"].append(_ok("**VERDICT: BLOCK**\n\n- rollback utestet"))
    out = _run()
    assert out.status is SecondOpinionStatus.DISSENT
    assert out.reviewer_model == "gpt-6-luna"
    assert out.reasons == ("- rollback utestet",)


@pytest.mark.parametrize("text", [
    "Innledning\n**VERDICT: PASS**",          # dom ikke på første linje
    "**Analysen sier VERDICT: PASS**",        # dom midt i linja
    "**VERDICT: PASS/BLOCK**",                # begge
    "**VERDICT: PASSABLE**",                  # ikke et helt ord
    "**VERDICT:**",                           # ingen dom
    "VERDICT: NOT BLOCK",                     # ikke formen
])
def test_decoration_does_not_widen_where_verdict_is_read(text):
    v, _ = c._parse_verdict(text)
    assert v is None
