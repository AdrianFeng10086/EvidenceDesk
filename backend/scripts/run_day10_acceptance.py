"""Day 10 v0.1 核心验收脚本：对三个演示案例完整走通 导入→检索回答→定位→补问→核对→条款对照→导出→删源保留摘录。

所有案例均来自 data/examples/ 下的自建演示材料，输出中显式标注演示数据。
运行方式：
    cd backend && python scripts/run_day10_acceptance.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent
sys.path.insert(0, str(BACKEND_DIR))


def _wait_ready(client, version_id: str, timeout: float = 15.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        resp = client.get(f"/api/documents/{version_id}/status")
        assert resp.status_code == 200, resp.text
        ver = resp.json()["version"]
        if ver["parse_status"] == "failed":
            raise RuntimeError(f"解析失败：{ver}")
        if ver["parse_status"] == "success" and ver["index_status"] == "ready":
            return ver
        time.sleep(0.02)
    raise TimeoutError(f"索引超时：{version_id}")


def _upload_file(client, workspace_id: str, path: Path) -> dict:
    files = {"file": (path.name, path.read_bytes(), "text/plain")}
    resp = client.post(f"/api/workspaces/{workspace_id}/documents", files=files)
    assert resp.status_code in (200, 201), resp.text
    return _wait_ready(client, resp.json()["version"]["id"])


def main() -> None:
    tmp_dir = Path(tempfile.mkdtemp(prefix="evidence-desk-day10-eval-"))
    os.environ["DATABASE_URL"] = f"sqlite:///{(tmp_dir / 'eval.db').as_posix()}"
    os.environ["UPLOAD_DIR"] = str(tmp_dir / "uploads")
    os.environ["CHROMA_PERSIST_DIR"] = str(tmp_dir / "chroma")
    os.environ["EMBEDDING_PROVIDER"] = "local"
    os.environ["INDEX_BACKFILL_ON_STARTUP"] = "false"
    os.environ.pop("LLM_API_KEY", None)

    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from core.database import SessionLocal
    from db.models import EvidenceSpan
    from main import app
    from schemas.answer import AnswerWithEvidenceOutput, ClaimSchema
    from services.grounded_answer import verify_and_persist_claims

    results_summary = {
        "version": "v0.1",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "data_disclaimer": (
            "本验收记录中的三个案例均使用 data/examples/ 下的自建演示规则文档，"
            "用于端到端验证导入、检索、定位、补问、核对、对照与报告导出链路，不代表真实机构制度。"
        ),
        "cases": [],
    }

    with TestClient(app) as client:
        # 创建两个自有空间以验证跨空间引用与报告来源区分
        ws_main = client.post("/api/workspaces", json={"name": "制度主空间（演示）"}).json()["id"]
        ws_aux = client.post("/api/workspaces", json={"name": "补充口径空间（演示）"}).json()["id"]

        case_specs = [
            {
                "key": "project_application",
                "title": "案例一：科研项目申报条件核查（演示数据）",
                "doc_path": PROJECT_ROOT
                / "data/examples/project-application/documents/演示规则_项目申报.txt",
                "query": "重点项目申报需要什么职称和年龄条件？校内预审和上级报送时间分别是何时？",
                "missing_fact_expected": "applicant_role",
                "facts_to_fill": [
                    {"key": "project_type", "value": "重点项目", "source": "user_input"},
                    {"key": "applicant_role", "value": "副教授", "source": "clarified"},
                    {"key": "recent_projects_count", "value": "1", "unit": "项", "source": "user_input"},
                ],
                "aux_doc": (
                    "演示补充口径_院系推荐.txt",
                    "已承担在研项目且未结题者，可以申报新的重点项目。\n",
                ),
            },
            {
                "key": "expense_reimbursement",
                "title": "案例二：员工费用报销核查（演示数据）",
                "doc_path": PROJECT_ROOT
                / "data/examples/expense-reimbursement/documents/演示规则_费用报销.txt",
                "query": "经理级及以上和普通员工差旅住宿费标准分别是多少？2000元以上需要什么发票？",
                "missing_fact_expected": "expense_type",
                "facts_to_fill": [
                    {"key": "expense_type", "value": "差旅住宿费", "source": "clarified"},
                    {"key": "city_tier", "value": "一线城市", "source": "user_input"},
                    {"key": "daily_amount", "value": "550", "unit": "元", "source": "user_input"},
                    {"key": "has_invoice", "value": "是", "source": "user_input"},
                ],
                "aux_doc": None,
            },
            {
                "key": "warranty_service",
                "title": "案例三：设备保修与服务条款核查（演示数据）",
                "doc_path": PROJECT_ROOT
                / "data/examples/warranty-service/documents/演示规则_设备保修.txt",
                "query": "主机和电池的保修期分别是多久？人为损坏是否保修？",
                "missing_fact_expected": "purchase_date",
                "facts_to_fill": [
                    {"key": "component_type", "value": "主机整机", "source": "user_input"},
                    {"key": "purchase_date", "value": "2026-06-01", "source": "clarified"},
                    {"key": "claim_date", "value": "2026-11-01", "source": "user_input"},
                    {"key": "damage_cause", "value": "正常使用故障", "source": "user_input"},
                ],
                "aux_doc": None,
            },
        ]

        sample_html_content = ""

        for spec in case_specs:
            ver_main = _upload_file(client, ws_main, spec["doc_path"])
            scope_items = [
                {"workspace_id": ws_main, "document_version_id": ver_main["id"]}
            ]
            ver_aux = None
            if spec["aux_doc"]:
                aux_name, aux_text = spec["aux_doc"]
                files = {"file": (aux_name, aux_text.encode("utf-8"), "text/plain")}
                r_aux = client.post(
                    f"/api/workspaces/{ws_aux}/documents", files=files
                )
                assert r_aux.status_code in (200, 201)
                ver_aux = _wait_ready(client, r_aux.json()["version"]["id"])
                scope_items.append(
                    {"workspace_id": ws_aux, "document_version_id": ver_aux["id"]}
                )

            case = client.post(
                "/api/cases",
                json={
                    "title": spec["title"],
                    "template_key": spec["key"],
                    "primary_workspace_id": ws_main,
                    "scope_items": scope_items,
                },
            ).json()

            # 1. 检索 + 定位验证
            ret = client.post(
                f"/api/cases/{case['id']}/retrieve",
                json={"query": spec["query"], "top_k": 5},
            ).json()
            assert ret["status"] == "ok" and len(ret["results"]) >= 1
            top_hit = ret["results"][0]
            page_content = client.get(
                f"/api/documents/{top_hit['document_version_id']}/content?page={top_hit['page']}"
            ).json()
            located_span = next(
                (s for s in page_content["spans"] if s["id"] == top_hit["id"]), None
            )
            assert located_span is not None

            # 2. 生成带证据结论并核验
            with SessionLocal() as db:
                verified = asyncio.run(
                    verify_and_persist_claims(
                        db,
                        run_id=ret["run_id"],
                        case_id=case["id"],
                        principal_id="demo_user",
                        query=spec["query"],
                        raw_output=AnswerWithEvidenceOutput(
                            claims=[
                                ClaimSchema(
                                    text=top_hit["text"].splitlines()[0].strip(),
                                    evidence_span_ids=[top_hit["id"]],
                                    statement_type="direct",
                                )
                            ]
                        ),
                        retrieval=ret,
                        use_llm_support_check=False,
                    )
                )

            # 3. 核对清单（未填事实 -> 缺关键事实补问）
            eval_before = client.post(
                f"/api/cases/{case['id']}/checklist/evaluate",
                json={"use_llm": False},
            ).json()
            clar_keys = [c["fact_key"] for c in eval_before["clarifications"]]

            # 4. 补齐事实 -> 自动重算 + 人工确认第一项
            eval_after = client.post(
                f"/api/cases/{case['id']}/facts",
                json={"facts": spec["facts_to_fill"], "auto_recheck": True},
            ).json()
            if eval_after["check_items"]:
                first_id = eval_after["check_items"][0]["id"]
                client.patch(
                    f"/api/cases/{case['id']}/checklist/{first_id}",
                    json={
                        "human_confirmed": True,
                        "confirmation_note": "v0.1 演示验收人工复核确认",
                    },
                )

            # 5. 条款对照（案例一专门验证：校内预审 vs 上级报送、以及跨空间相反要求冲突）
            comparisons = []
            if spec["key"] == "project_application":
                from services.grounded_answer import _find_verified_substring, _get_or_create_subspan

                with SessionLocal() as db:
                    main_spans = db.scalars(
                        select(EvidenceSpan).where(
                            EvidenceSpan.document_version_id == ver_main["id"]
                        )
                    ).all()
                    aux_spans = db.scalars(
                        select(EvidenceSpan).where(
                            EvidenceSpan.document_version_id == ver_aux["id"]
                        )
                    ).all()
                    sp_time_block = next(s for s in main_spans if "校内预审" in s.text)
                    off_pre = _find_verified_substring(
                        sp_time_block.text, "校内预审时间：2024 年 11 月 1 日。"
                    )
                    off_up = _find_verified_substring(
                        sp_time_block.text, "上级报送时间：2024 年 11 月 20 日。"
                    )
                    assert off_pre and off_up
                    sp_pre = _get_or_create_subspan(
                        db,
                        parent_span=sp_time_block,
                        offset_start=off_pre[0],
                        offset_end=off_pre[1],
                        kind="quote",
                    )
                    sp_up = _get_or_create_subspan(
                        db,
                        parent_span=sp_time_block,
                        offset_start=off_up[0],
                        offset_end=off_up[1],
                        kind="quote",
                    )
                    sp_no = next(s for s in main_spans if "不得申报" in s.text)
                    sp_yes = aux_spans[0]
                    db.commit()
                    sp_pre_id, sp_up_id, sp_no_id, sp_yes_id = (
                        sp_pre.id,
                        sp_up.id,
                        sp_no.id,
                        sp_yes.id,
                    )

                comparisons.append(
                    client.post(
                        f"/api/cases/{case['id']}/compare",
                        json={
                            "left_span_id": sp_pre_id,
                            "right_span_id": sp_up_id,
                            "topic": "校内预审与上级报送时间对照",
                        },
                    ).json()
                )
                comparisons.append(
                    client.post(
                        f"/api/cases/{case['id']}/compare",
                        json={
                            "left_span_id": sp_no_id,
                            "right_span_id": sp_yes_id,
                            "topic": "在研未结题人员申报资格跨空间对照",
                        },
                    ).json()
                )

            # 6. 导出 HTML/JSON 报告快照
            rpt = client.post(
                f"/api/cases/{case['id']}/reports",
                json={"is_demo_data": True, "comparisons": comparisons},
            ).json()
            rpt_html = client.get(f"/api/reports/{rpt['id']}?format=html").text

            post_delete_check = None
            if spec["key"] == "project_application" and ver_aux is not None:
                sample_html_content = rpt_html
                # 导出后软删除补充空间文档，验证报告摘录保留且状态标注已删除
                client.delete(
                    f"/api/workspaces/{ws_aux}/documents/{ver_aux['document_id']}"
                )
                after_del = client.get(f"/api/reports/{rpt['id']}?format=json").json()
                aux_ev = next(
                    (e for e in after_del["evidences"] if e["workspace_id"] == ws_aux),
                    None,
                )
                post_delete_check = {
                    "deleted_document_name": aux_ev["document_name"] if aux_ev else None,
                    "excerpt_preserved": bool(aux_ev and aux_ev["text"]),
                    "source_status_at_export": aux_ev["source_status_at_export"] if aux_ev else None,
                    "current_source_status": aux_ev["current_source_status"] if aux_ev else None,
                    "source_deleted_after_export": aux_ev["source_deleted_after_export"] if aux_ev else False,
                }

            results_summary["cases"].append(
                {
                    "template_key": spec["key"],
                    "title": spec["title"],
                    "is_demo_data": True,
                    "case_id": case["id"],
                    "retrieval_hits": len(ret["results"]),
                    "located_span_id": located_span["id"],
                    "verified_claims_count": len(verified["claims"]),
                    "clarification_keys_before_facts": clar_keys,
                    "checklist_summary_after_facts": eval_after["summary"],
                    "comparisons": [
                        {
                            "topic": c["topic"],
                            "comparison_status": c["comparison_status"],
                            "status_label": c["status_label"],
                            "left_workspace": c["left"]["workspace_name"],
                            "right_workspace": c["right"]["workspace_name"],
                        }
                        for c in comparisons
                    ],
                    "report_id": rpt["id"],
                    "report_evidence_workspaces": sorted(
                        {e["workspace_name"] for e in rpt["evidences"]}
                    ),
                    "report_html_length": len(rpt_html),
                    "post_delete_preservation": post_delete_check,
                }
            )

    eval_dir = PROJECT_ROOT / "data" / "eval"
    eval_dir.mkdir(parents=True, exist_ok=True)
    out_json = eval_dir / "day10-three-cases-results.json"
    out_json.write_text(
        json.dumps(results_summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if sample_html_content:
        out_html = eval_dir / "day10-project-application-report.html"
        out_html.write_text(sample_html_content, encoding="utf-8")

    print("Saved:", out_json)
    print(json.dumps(results_summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
