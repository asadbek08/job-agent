import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from src.db import JobDatabase
from src.models import ApplicationRecord
from src.web_ui import create_app


def _make_temp_root(tmp_path: Path) -> Path:
    src_root = Path(__file__).resolve().parent.parent
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    for fname, fallback in (
        ("profile.yaml", "profile.example.yaml"),
        ("search.yaml", "search.example.yaml"),
        ("base_cv.tex", "base_cv.example.tex"),
    ):
        src_file = src_root / "config" / fname
        if not src_file.exists():
            src_file = src_root / "config" / fallback
        shutil.copy2(src_file, cfg_dir / fname)
    pdf_src = src_root / "config" / "base_cv.pdf"
    if pdf_src.exists():
        shutil.copy2(pdf_src, cfg_dir / "base_cv.pdf")
    else:
        (cfg_dir / "base_cv.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    (tmp_path / "logs").mkdir(exist_ok=True)
    (tmp_path / "outputs" / "reports").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data").mkdir(exist_ok=True)
    return tmp_path


def test_overview_and_applications_crud(tmp_path: Path):
    root = _make_temp_root(tmp_path)
    db = JobDatabase(root / "data" / "jobs.db")
    db.upsert(
        ApplicationRecord(
            job_id="990011",
            title="AI Engineer",
            company="TestCorp",
            location="Turin, Italy",
            url="https://www.linkedin.com/jobs/view/990011/",
            is_easy_apply=False,
            fit_score=86,
            status="external_ready",
            pipeline_stage="external_ready",
            reason="Great match",
        )
    )

    client = TestClient(create_app(root))

    home = client.get("/")
    assert home.status_code == 200
    assert "jobagent.ai" in home.text
    assert "view-switcher" in home.text

    ov = client.get("/api/overview")
    assert ov.status_code == 200
    ov_data = ov.json()
    assert ov_data["summary"]["external_ready"] == 1
    assert ov_data["quotas"]["max_easy_apply_per_day"] >= 1

    apps = client.get("/api/applications?stage=external_ready")
    assert apps.status_code == 200
    assert apps.json()["total"] == 1

    patch = client.patch(
        "/api/applications/990011",
        json={"pipeline_stage": "interview", "reason": "Invited to tech screen"},
    )
    assert patch.status_code == 200
    assert patch.json()["item"]["pipeline_stage"] == "interview"
    assert patch.json()["item"]["reason"] == "Invited to tech screen"

    dele = client.delete("/api/applications/990011")
    assert dele.status_code == 200
    assert client.get("/api/applications/990011").status_code == 404


def test_config_roundtrip_and_path_security(tmp_path: Path):
    root = _make_temp_root(tmp_path)
    client = TestClient(create_app(root))

    sc = client.get("/api/config/search").json()["config"]
    sc["daily_limits"]["max_easy_apply_per_day"] = 6
    put_sc = client.put("/api/config/search", json={"config": sc})
    assert put_sc.status_code == 200
    assert put_sc.json()["config"]["daily_limits"]["max_easy_apply_per_day"] == 6

    pf = client.get("/api/config/profile").json()["profile"]
    pf["logistics"]["notice_period_days"] = 15
    put_pf = client.put("/api/config/profile", json={"profile": pf})
    assert put_pf.status_code == 200
    assert put_pf.json()["profile"]["logistics"]["notice_period_days"] == 15

    # Artifact endpoint must block files outside outputs/config
    evil = client.get("/api/files/artifact", params={"path": "/etc/passwd"})
    assert evil.status_code == 403
