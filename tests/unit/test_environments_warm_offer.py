"""The question setup asks before a warm machine may bill (openajar.environments.warm_cli), and its answers."""

from __future__ import annotations

import pytest

from openajar.environments import warm_cli
from openajar.environments.models import load_settings

QUESTION = ("Keep one machine warm, so an agent's next open takes seconds instead of about a minute? It bills while "
            "it waits: EUR 0.0106 an hour, about EUR 0.31 a day if no agent takes it. openajar books at most EUR 0.35 "
            "a day for warm machines (warm_daily_eur in environments.toml). A warm machine counts against your "
            "limits. Keep one warm?")


def test_the_question_says_the_price_an_hour_and_a_day_and_the_cap():
    assert warm_cli.question(0.0106, 50, 0.35) == QUESTION  # a cx23 on Hetzner, the defaults
    assert "—" not in QUESTION
    assert warm_cli.day_eur(0.0106, 50) == 0.31  # 29 machines a day, one started hour each
    assert warm_cli.day_eur(0.0106, 120) == 0.25  # 12 machines of two hours


def _offer(tmp_path, monkeypatch, price, *, answer=None, tty=False, said=None):
    monkeypatch.setattr(warm_cli, "_plan_price", lambda home: price)
    monkeypatch.setattr(warm_cli.sys.stdin, "isatty", lambda: tty)
    out: list[str] = []
    asked: list[str] = []

    def ask(text):
        asked.append(text)
        return said

    warm_cli.offer(tmp_path, answer=answer, echo=out.append, ask=ask)
    return "\n".join(out), asked, load_settings(tmp_path)


def test_a_free_provider_asks_nothing_and_keeps_one(tmp_path, monkeypatch):
    out, asked, s = _offer(tmp_path, monkeypatch, 0.0, tty=True)
    assert not asked and "one machine is kept warm" in out and s.warm is None and not s.warm_paid


@pytest.mark.parametrize("said", [True, False])
def test_a_paid_provider_asks_once_in_a_terminal(tmp_path, monkeypatch, said):
    out, asked, s = _offer(tmp_path, monkeypatch, 0.0106, tty=True, said=said)
    assert asked == [QUESTION]
    assert s.warm_paid is said and s.warm is None
    assert ("Warm pool: on" if said else "Warm pool: off") in out
    if said:  # asked once: the next setup only says how it stands
        out, asked, _s = _offer(tmp_path, monkeypatch, 0.0106, tty=True, said=False)
        assert not asked and "as you said yes" in out


def test_without_a_terminal_it_asks_nothing_and_says_how(tmp_path, monkeypatch):
    out, asked, s = _offer(tmp_path, monkeypatch, 0.0106)
    assert not asked and not s.warm_paid and "--warm" in out and "EUR 0.0106 an hour" in out


def test_the_flags_answer_it(tmp_path, monkeypatch):
    _out, asked, s = _offer(tmp_path, monkeypatch, 0.0106, answer=True)
    assert not asked and s.warm_paid
    out, asked, s = _offer(tmp_path, monkeypatch, 0.0106, answer=False)
    assert not asked and s.warm == 0 and "Warm pool: off" in out


def test_no_provider_yet_says_nothing(tmp_path, monkeypatch):
    out, asked, s = _offer(tmp_path, monkeypatch, None, tty=True)
    assert out == "" and not asked and not s.warm_paid


def test_the_default_cap_lets_one_warm_cx23_wait_a_whole_day():
    from openajar.environments.models import EnvSettings

    s = EnvSettings()
    assert s.warm_daily_eur == 0.35 and warm_cli.day_eur(0.0106, s.warm_minutes) <= s.warm_daily_eur
