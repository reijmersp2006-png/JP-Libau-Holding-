"""Master Prompt 9.4: fail-closed. Geen orders als de actuele noodstop-status niet vast te stellen is.

Getest met de echte ``.github/scripts/kill-probe.sh`` tegen echte git-repo's: beide noodstopkanalen,
netwerkuitval, gelijktijdige probes, herstel, en dat er nooit iets verkocht of opgeheven wordt.
"""

import json
import os
import shutil
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from jplh.commands import answer
from jplh.config import load_config
from jplh.desks import open_desks
from jplh.models import Side, Signal
from jplh.paper import build_demo
from jplh.risk import RiskEngine
from jplh.site import safety_state
from jplh.store import Store

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / ".github" / "scripts" / "kill-probe.sh"
NOW = datetime(2026, 11, 24, 15, 5, tzinfo=UTC)
needs_git = pytest.mark.skipif(shutil.which("git") is None or shutil.which("flock") is None,
                               reason="git/flock nodig")
NOOD = yaml.safe_load((ROOT / ".github" / "workflows" / "noodstop.yml").read_text())
NSTEPS = {s["name"]: s["run"] for s in NOOD["jobs"]["noodstop"]["steps"]}


def git(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    home = tmp_path_factory.mktemp("fc") / "home"
    build_demo(load_config(None), home, hours=6, now=NOW, history_days=3)
    return home


@pytest.fixture()
def world(tmp_path, demo):
    """Opgeslagen stand (bare repo) en een ronde die hem al opgehaald heeft (map met ./state)."""
    work = tmp_path / "work"
    shutil.copytree(demo, work, ignore=shutil.ignore_patterns("demo", "site"))
    git("init", "-q", "-b", "paper-data", cwd=work)
    git("-c", "user.name=t", "-c", "user.email=t@t", "add", "-A", cwd=work)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "Paper-ronde", cwd=work)
    bare = tmp_path / "state.git"
    git("clone", "-q", "--bare", str(work), str(bare))
    rnd = tmp_path / "ronde"
    shutil.copytree(work, rnd, ignore=shutil.ignore_patterns(".git"))
    git("clone", "-q", "--branch", "paper-data", f"file://{bare}", str(rnd / "state"))
    return tmp_path, bare, rnd


def probe(rnd):
    return subprocess.run(["bash", str(PROBE)], cwd=rnd, capture_output=True, text=True).returncode


def workflow_stop(tmp, bare, actie="stop", **env):
    cwd = tmp / f"nood-{actie}-{time.monotonic_ns()}"
    cwd.mkdir()
    full = {**os.environ, "STATE_REPO": "", "GITHUB_RUN_ID": "1", "DOOR": "eigenaar", "REDEN": "test",
            "BEVESTIGING": "", "ACTIE": actie, **env}
    for name, script in NSTEPS.items():
        script = script.replace("https://x-access-token:${TOKEN}@github.com/${GITHUB_REPOSITORY}.git", str(bare))
        r = subprocess.run(["bash", "-e", "-c", script.replace("sleep 5", "true")], cwd=cwd, env=full,
                           capture_output=True, text=True)
        assert r.returncode == 0, name + r.stdout + r.stderr


def fail_closed(monkeypatch, rnd, max_age="30"):
    monkeypatch.setenv("JPLH_FAIL_CLOSED", "1")
    monkeypatch.setenv("JPLH_KILL_PROBE", f"bash {PROBE}")
    monkeypatch.setenv("JPLH_KILL_MAX_AGE", max_age)


def buy(home):
    """Een echte order via de echte keten: desk -> risico -> broker."""
    market = Store(home / "data" / "holding.sqlite3")
    desk = open_desks(load_config(home / "config" / "holding.toml"), home, market)["stocks"]
    sym = desk.instruments[0].symbol
    before = dict(desk.holding.portfolio.positions)
    d = desk.holding.submit(Signal(sym, Side.BUY, "test", "test", 25.0), NOW)
    after = dict(desk.holding.portfolio.positions)
    market.close()
    return d, before, after


def rules(decision):
    return {c.rule: c.passed for c in decision.checks}


# ---------------------------------------------------------------- uit = niets verandert

def test_off_by_default_nothing_changes(world, monkeypatch):
    _, _, rnd = world
    monkeypatch.delenv("JPLH_FAIL_CLOSED", raising=False)
    assert RiskEngine(load_config(None), rnd).technical_pause() is None
    d, _, _ = buy(rnd)
    assert "veiligheidspauze" not in rules(d)
    assert RiskEngine(load_config(None), None).technical_pause() is None          # backtest/holdout: nooit


# ---------------------------------------------------------------- netwerk goed / uitval / herstel

@needs_git
def test_network_ok_allows_the_order_path(world, monkeypatch):
    _, _, rnd = world
    fail_closed(monkeypatch, rnd)
    d, _, _ = buy(rnd)
    assert rules(d).get("veiligheidspauze") is None and rules(d)["noodstop"] is True
    assert (rnd / ".kill-checked").is_file()


@needs_git
def test_network_failure_blocks_every_order_and_sells_nothing(world, monkeypatch):
    _, bare, rnd = world
    fail_closed(monkeypatch, rnd)
    git("-C", str(rnd / "state"), "remote", "set-url", "origin", "file:///bestaat/niet")
    d, before, after = buy(rnd)
    assert not d.approved and rules(d)["veiligheidspauze"] is False
    assert rules(d)["noodstop"] is True                              # technische pauze, geen handmatige noodstop
    assert before == after and not (rnd / "KILL").exists()           # niets gekocht, verkocht of noodstop gezet
    log = [json.loads(x) for x in (rnd / "logs" / "veiligheid.jsonl").read_text().splitlines()]
    assert log[-1]["soort"] == "technische-pauze" and "onbereikbaar" in log[-1]["reden"]
    s = safety_state(rnd, datetime.now(tz=UTC))
    assert s["fail_closed"] and s["technical_pause_recent"] and not s["manual_stop"]
    # herstel: netwerk terug -> technische pauze weg, zonder dat iemand iets hoeft te doen
    git("-C", str(rnd / "state"), "remote", "set-url", "origin", f"file://{bare}")
    d2, _, _ = buy(rnd)
    assert rules(d2).get("veiligheidspauze") is None


def test_stale_or_missing_confirmation_is_a_technical_pause(tmp_path, monkeypatch):
    monkeypatch.setenv("JPLH_FAIL_CLOSED", "1")
    monkeypatch.delenv("JPLH_KILL_PROBE", raising=False)
    eng = RiskEngine(load_config(None), tmp_path)
    assert "nooit bevestigd" in eng.technical_pause()
    (tmp_path / ".kill-checked").write_text(str(time.time() - 120))
    assert "oud" in eng.technical_pause()
    (tmp_path / ".kill-checked").write_text(str(time.time()))
    assert eng.technical_pause() is None


def test_a_hanging_probe_is_a_technical_pause(tmp_path, monkeypatch):
    monkeypatch.setenv("JPLH_FAIL_CLOSED", "1")
    monkeypatch.setenv("JPLH_KILL_PROBE", "sleep 5")
    monkeypatch.setenv("JPLH_KILL_PROBE_TIMEOUT", "0.5")
    assert "onbereikbaar" in RiskEngine(load_config(None), tmp_path).technical_pause()


# ---------------------------------------------------------------- beide noodstopkanalen

@needs_git
def test_github_stop_during_the_round_blocks_the_next_order_without_delay(world, monkeypatch):
    tmp, bare, rnd = world
    fail_closed(monkeypatch, rnd)
    assert rules(buy(rnd)[0])["noodstop"] is True
    workflow_stop(tmp, bare, "stop")                                 # midden in de ronde, via GitHub
    d, before, after = buy(rnd)                                      # volgende order: probe haalt KILL op
    assert not d.approved and rules(d)["noodstop"] is False and "veiligheidspauze" not in rules(d)
    assert before == after
    # een handmatige noodstop verdwijnt nooit vanzelf: ook niet als hij op de opslag al hervat is
    workflow_stop(tmp, bare, "hervat", BEVESTIGING="HERVAT")
    assert probe(rnd) == 0 and (rnd / "KILL").exists()


def test_telegram_stop_and_resume(demo, tmp_path):
    home = tmp_path / "h"
    shutil.copytree(demo, home)
    market = Store(home / "data" / "holding.sqlite3")
    cfg = load_config(home / "config" / "holding.toml")
    assert "AAN" in answer("/noodstop", cfg, home, market, NOW) and (home / "KILL").exists()
    d, before, after = buy(home)
    assert not d.approved and rules(d)["noodstop"] is False and before == after
    assert "uit" in answer("/hervat", cfg, home, market, NOW) and not (home / "KILL").exists()
    market.close()


# ---------------------------------------------------------------- gelijktijdigheid

@needs_git
def test_concurrent_probes_never_fail_each_other(world):
    _, _, rnd = world
    codes = []
    threads = [threading.Thread(target=lambda: codes.append(probe(rnd))) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert codes == [0] * 6


def test_risk_pauses_and_holdout_are_untouched():
    text = (ROOT / "src" / "jplh" / "risk.py").read_text()
    assert "paused_reason" in text and "niet_gepauzeerd" in text          # afdelingspauzes blijven gelden
    paper = (ROOT / ".github" / "workflows" / "paper.yml").read_text()
    assert "vars.FAIL_CLOSED == 'aan'" in paper                           # alleen aan na Phils akkoord
    probe_text = PROBE.read_text()
    assert "rm" not in probe_text.split("set -u", 1)[1]                    # de probe haalt nooit een KILL weg
