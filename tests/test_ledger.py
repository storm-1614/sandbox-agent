import json
import pytest
import app


def test_reset_and_resubmit(tmp_path, monkeypatch):
    path = tmp_path / "ledger.json"
    monkeypatch.setattr(app, "LEDGER_FILE", path)
    d = {"company": dict(matchId=1, userId=2, id=3, period=3)}
    path.write_text(json.dumps({"1:2": {"retained": -115}}))
    assert app._load_retained(d) == 0
    d["company"]["period"] = 4
    with pytest.raises(app.HTTPException):
        app._load_retained(d)
    d["company"]["period"] = 3
    app._add_retained(d, -115, 0)
    d["company"]["period"] = 7
    app._add_retained(d, -45, 1)
    assert app._load_retained(d) == -115
    d["company"]["period"] = 0
    assert app._load_retained(d) == 0
    app._add_retained(d, -80, 0)
    app._add_retained(d, -80, 0)
    d["company"]["period"] = 4
    assert app._load_retained(d) == -80
    d["company"]["id"] = 4
    with pytest.raises(app.HTTPException):
        app._load_retained(d)
    path.write_text("{")
    with pytest.raises(app.HTTPException):
        app._load_retained(d)


def test_pending_previous_year_after_rollover(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "LEDGER_FILE", tmp_path / "ledger.json")
    d = {"company": dict(matchId=1, userId=2, id=3, period=4), "ops":["txbb", "tfgg"]}
    assert app._load_retained(d) == 0
    app._add_retained(d, -70, app._ledger_year(d))
    d["ops"] = ["tfgg"]
    assert app._load_retained(d) == -70
    d["company"]["period"] = 8
    d["ops"] = ["txbb"]
    assert app._load_retained(d) == -70
