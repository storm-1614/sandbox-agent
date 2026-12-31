#!/usr/bin/env python3
"""对话式经营智能体的自学习记忆层。

只使用本地文件，不连接比赛平台。核心命令：
  retrieve  按当前阶段/标签检索硬规则入口、可复用经验和最近事件
  record    追加一步完整经验（观察-决策-结果-验证-反思），并更新经验卡
  add-lesson / update-lesson  维护结构化经验条目
  summary / card / playbook   查看与重建记忆
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
WORKDIR = Path(os.environ.get("SANDBOX_MEMORY_DIR", ROOT / "memory"))
EPISODES_PATH = WORKDIR / "episodes.jsonl"
LESSONS_PATH = WORKDIR / "lessons.json"
RULES_PATH = ROOT / "docs" / "rules_map.json"
STRATEGY_DIR = ROOT / "docs" / "strategy"
CARD_PATH = WORKDIR / "memory_card.md"
PLAYBOOK_PATH = WORKDIR / "playbook.md"
CHANGELOG_PATH = WORKDIR / "CHANGELOG.md"
STATUS_PATH = WORKDIR / "status.json"
MAX_CARD_EPISODES = 8
VALID_STATUS = {"active", "candidate", "retired"}


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S%z")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _ensure() -> None:
    WORKDIR.mkdir(parents=True, exist_ok=True)
    if not EPISODES_PATH.exists():
        EPISODES_PATH.write_text("", encoding="utf-8")
    if not CHANGELOG_PATH.exists():
        CHANGELOG_PATH.write_text("# 自学习变更日志\n\n", encoding="utf-8")


def _load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def load_lessons() -> list[dict[str, Any]]:
    _ensure()
    data = _load_json(LESSONS_PATH, {"version": 1, "lessons": []})
    lessons = data.get("lessons", []) if isinstance(data, dict) else []
    return [x for x in lessons if isinstance(x, dict)]


def save_lessons(lessons: list[dict[str, Any]]) -> None:
    _ensure()
    _atomic_write(
        LESSONS_PATH,
        json.dumps({"version": 1, "lessons": lessons}, ensure_ascii=False, indent=2) + "\n",
    )


def load_episodes() -> list[dict[str, Any]]:
    _ensure()
    out: list[dict[str, Any]] = []
    for line in EPISODES_PATH.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                out.append(item)
    return out


def _operating_history(episodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """示例与旧局资料整理记录不表示本局发生过操作。"""
    return [ep for ep in episodes if ep.get("stage") not in {"示例", "历史资料整理"}]


def load_rules_map() -> list[dict[str, Any]]:
    data = _load_json(RULES_PATH, [])
    return data if isinstance(data, list) else []


def _append_changelog(text: str) -> None:
    with CHANGELOG_PATH.open("a", encoding="utf-8") as f:
        f.write(f"- {_now()} {text}\n")


def _next_id(items: list[dict[str, Any]], prefix: str) -> str:
    nums = []
    for item in items:
        raw = str(item.get("id", ""))
        if raw.startswith(prefix) and raw[len(prefix):].isdigit():
            nums.append(int(raw[len(prefix):]))
    return f"{prefix}{(max(nums) + 1 if nums else 1):06d}"


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [x.strip() for x in value.replace("，", ",").split(",") if x.strip()]
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    return [str(value).strip()]


def _validate_lesson(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("lesson 必须是对象")
    title = str(raw.get("title", "")).strip()
    action = str(raw.get("action", "")).strip()
    if not title or not action:
        raise ValueError("lesson 需要 title 和 action")
    try:
        conf = float(raw.get("confidence", 0.6))
    except (TypeError, ValueError) as exc:
        raise ValueError("confidence 必须是 0~1 数字") from exc
    if not 0 <= conf <= 1:
        raise ValueError("confidence 必须是 0~1 数字")
    status = str(raw.get("status", "active" if conf >= 0.7 else "candidate")).strip()
    if status not in VALID_STATUS:
        raise ValueError("status 只能是 active/candidate/retired")
    tags = _as_list(raw.get("tags"))
    return {
        "title": title,
        "trigger": str(raw.get("trigger", title)).strip(),
        "action": action,
        "avoid": str(raw.get("avoid", "")).strip(),
        "tags": tags,
        "confidence": round(conf, 2),
        "status": status,
        "source": str(raw.get("source", "")).strip(),
        "evidence": _as_list(raw.get("evidence")),
        "citations": _as_list(raw.get("citations")),
    }


def _merge_lesson(existing: dict[str, Any], incoming: dict[str, Any], source: str) -> None:
    exists_ev = existing.setdefault("evidence", [])
    if source and source not in exists_ev:
        exists_ev.append(source)
    existing["observations"] = int(existing.get("observations", 0)) + 1
    existing["confidence"] = round(min(0.95, float(existing.get("confidence", 0.6)) + 0.02), 2)
    exiting_status = existing.get("status", "candidate")
    if exiting_status == "candidate" and existing["confidence"] >= 0.7:
        existing["status"] = "active"
    if incoming.get("action"):
        existing["action"] = incoming["action"]
    if incoming.get("avoid"):
        existing["avoid"] = incoming["avoid"]
    if incoming.get("trigger"):
        existing["trigger"] = incoming["trigger"]
    merged_tags = sorted(set(_as_list(existing.get("tags"))) | set(_as_list(incoming.get("tags"))))
    existing["tags"] = merged_tags
    existing["last_seen"] = _now()


def add_lesson(raw: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """新增或合并一条经验。返回 (lesson, 是否新建)。"""
    incoming = _validate_lesson(raw)
    lessons = load_lessons()
    key_title = incoming["title"].lower()
    key_trigger = incoming["trigger"].lower()
    for old in lessons:
        if str(old.get("title", "")).lower() == key_title and str(old.get("trigger", "")).lower() == key_trigger:
            _merge_lesson(old, incoming, incoming.get("source", ""))
            save_lessons(lessons)
            _append_changelog(f"合并经验 {old['id']}：《{old['title']}》")
            return old, False
    now = _now()
    item = dict(incoming)
    item.update(
        id=_next_id(lessons, "L"),
        created_at=now,
        last_seen=now,
        observations=1,
    )
    if not item["evidence"] and item["source"]:
        item["evidence"] = [item["source"]]
    lessons.append(item)
    save_lessons(lessons)
    _append_changelog(f"新增经验 {item['id']}：《{item['title']}》 confidence={item['confidence']} status={item['status']}")
    return item, True


def update_lesson(lesson_id: str, **changes: Any) -> dict[str, Any]:
    lessons = load_lessons()
    target = next((x for x in lessons if x.get("id") == lesson_id), None)
    if target is None:
        raise ValueError(f"找不到经验 {lesson_id}")
    if "confidence" in changes and changes["confidence"] is not None:
        conf = float(changes["confidence"])
        if not 0 <= conf <= 1:
            raise ValueError("confidence 必须是 0~1 数字")
        target["confidence"] = round(conf, 2)
    if changes.get("status"):
        status = str(changes["status"])
        if status not in VALID_STATUS:
            raise ValueError("status 只能是 active/candidate/retired")
        target["status"] = status
    if changes.get("evidence"):
        for item in _as_list(changes["evidence"]):
            if item not in target.setdefault("evidence", []):
                target["evidence"].append(item)
    if changes.get("action"):
        target["action"] = str(changes["action"])
    if changes.get("avoid"):
        target["avoid"] = str(changes["avoid"])
    target["last_seen"] = _now()
    save_lessons(lessons)
    _append_changelog(
        f"更新经验 {lesson_id}：status={target.get('status')} confidence={target.get('confidence')}"
    )
    return target


def record_episode(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("记录必须是 JSON 对象")
    for key in ("summary",):
        if not str(payload.get(key, "")).strip():
            raise ValueError(f"缺少 {key}")
    try:
        year = int(payload["year"])
        quarter = int(payload["quarter"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("year 和 quarter 必填且为整数") from exc
    if not 1 <= year <= 6:
        raise ValueError("year 必须在 1~6")
    if not 1 <= quarter <= 4:
        raise ValueError("quarter 必须在 1~4")
    stage = str(payload.get("stage", "执行")).strip()
    if not stage:
        raise ValueError("stage 不能为空")
    episodes = load_episodes()
    episode_id = _next_id(episodes, "E")
    ts = _now()
    lesson_inputs = payload.get("lessons") or []
    if not isinstance(lesson_inputs, list):
        raise ValueError("lessons 必须是数组")
    created: list[dict[str, Any]] = []
    updated: list[dict[str, Any]] = []
    source = f"episode:{episode_id}"
    for raw in lesson_inputs:
        if not isinstance(raw, dict):
            raise ValueError("lessons 中每一项必须是对象")
        item = dict(raw)
        item.setdefault("source", source)
        lesson, is_new = add_lesson(item)
        if is_new:
            created.append(lesson)
        else:
            updated.append(lesson)
    episode = {
        "id": episode_id,
        "ts": ts,
        "session": str(payload.get("session", "default")),
        "year": year,
        "quarter": quarter,
        "stage": stage,
        "summary": str(payload["summary"]).strip(),
        "tags": _as_list(payload.get("tags")),
        "observation": payload.get("observation", {}),
        "decision": payload.get("decision", {}),
        "expected": payload.get("expected", {}),
        "actual": payload.get("actual", {}),
        "verification": payload.get("verification", {}),
        "reward": payload.get("reward"),
        "lesson_ids": [x["id"] for x in created + updated],
        "open_questions": _as_list(payload.get("open_questions")),
    }
    _ensure()
    with EPISODES_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(episode, ensure_ascii=False) + "\n")
    _append_changelog(f"记录 {episode_id}：Y{year}Q{quarter} {stage} {episode['summary'][:60]}")
    refresh_views()
    return {
        "ok": True,
        "episode_id": episode_id,
        "lessons_created": [x["id"] for x in created],
        "lessons_updated": [x["id"] for x in updated],
        "episodes_total": len(episodes) + 1,
    }


def _matches(word: str, text: str) -> bool:
    """中文允许子串，操作码与产品编号须有边界，避免 dd 命中 ddyl。"""
    word = word.strip().casefold()
    text = text.casefold()
    if not word:
        return False
    if word.isascii() and word.isalnum():
        return bool(re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", text))
    return word in text


def _strategy_refs(year: int | None, quarter: int | None, text: str) -> list[dict[str, Any]]:
    """按主题检索历史案例，年季仅用于同主题排序或无主题时导航。"""
    ranked = []
    for item in _load_json(STRATEGY_DIR / "index.json", []):
        hits = sum(_matches(k, text) for k in item["keywords"])
        period = int(year in item.get("years", [])) + int(quarter in item.get("quarters", []))
        if hits or (period and text.strip() in ("", "决策", "执行", "复盘")):
            ranked.append((hits, period, item))
    ranked.sort(key=lambda row: (-row[0], -row[1]))
    return [dict(item, file="docs/strategy/" + item["file"]) for _, _, item in ranked[:3]]


def _market_refs(year: int | None, text: str) -> list[dict[str, str]]:
    """只在点名产品或市场时查旧局，保留零订单组合。"""
    if year not in range(2, 7):
        return []
    products = {p for p in ("P1", "P2", "P3", "P4", "P5") if _matches(p, text)}
    markets = {m for m in ("本地", "区域", "国内", "亚洲", "国际") if m in text}
    if not (products or markets):
        return []
    with (STRATEGY_DIR / "data" / "markets.csv").open(encoding="utf-8", newline="") as f:
        return [
            row for row in csv.DictReader(f)
            if row["年份"] == str(year)
            and (not products or row["产品"] in products)
            and (not markets or row["市场"] in markets)
        ]


def _lesson_score(lesson: dict[str, Any], tags: set[str], phase: str) -> float:
    lesson_tags = {str(x).casefold() for x in lesson.get("tags", [])}
    query = {tag.casefold() for tag in tags} - {"决策", "执行", "复盘"}
    score = 3.0 * len(query & lesson_tags)
    blob = " ".join(
        str(lesson.get(k, "")) for k in ("title", "trigger", "action", "avoid")
    ) + " " + " ".join(lesson_tags)
    for tag in query:
        if _matches(tag, blob):
            score += 1.0
        elif any(_matches(k, tag) for k in lesson_tags):
            score += 2.0
    if query and not score:
        return 0.0
    if phase.casefold() in query and _matches(phase, blob):
        score += 1.0
    if lesson.get("status") == "active":
        score += 2.0
    score += float(lesson.get("confidence", 0.0))
    return score


def _period_score(lesson: dict[str, Any], year: int | None, quarter: int | None) -> float:
    tags = set(lesson.get("tags", []))
    adjustment = 0.0
    if year is not None and 1 <= year <= 6:
        years = {f"第{n}年" for n in "一二三四五六"}
        if tags & years:
            adjustment += 1.0 if f"第{'一二三四五六'[year-1]}年" in tags else -2.5
    if quarter is not None and tags & {"Q1", "Q2", "Q3", "Q4"}:
        adjustment += 0.5 if f"Q{quarter}" in tags else -1.0
    return adjustment


def retrieve(
    year: int | None = None,
    quarter: int | None = None,
    phase: str = "",
    tags: list[str] | None = None,
    limit: int = 8,
    include_candidates: bool = False,
) -> dict[str, Any]:
    tags = tags or []
    tagset = {str(x).strip() for x in tags if str(x).strip()}
    if phase:
        tagset.add(phase)
    lessons = load_lessons()
    scored = []
    for lesson in lessons:
        if lesson.get("status") == "retired":
            continue
        if lesson.get("status") == "candidate" and not include_candidates:
            continue
        score = _lesson_score(lesson, tagset, phase)
        if score > 0:
            scored.append((score + _period_score(lesson, year, quarter), lesson))
    scored.sort(key=lambda x: (-x[0], -float(x[1].get("confidence", 0)), str(x[1].get("id", ""))))
    selected = [dict(x[1], _score=round(x[0], 2)) for x in scored[:limit]]
    rules = []
    text = " ".join(sorted(tagset))
    for item in load_rules_map():
        hits = sum(_matches(kw, text) for kw in item.get("keywords", []))
        if hits:
            rules.append((hits, item))
    rules.sort(key=lambda x: -x[0])
    rule_refs = [x[1] for x in rules[:4]]
    episodes = load_episodes()
    history = _operating_history(episodes)
    recent = []
    for ep in reversed(history):
        if year is not None and int(ep.get("year", 0)) != int(year):
            continue
        if quarter is not None and int(ep.get("quarter", 0)) != int(quarter):
            continue
        recent.append(ep)
        if len(recent) >= 5:
            break
    if not recent:
        recent = list(reversed(history[-5:]))
    return {
        "year": year,
        "quarter": quarter,
        "phase": phase,
        "tags": sorted(tagset),
        "rules": rule_refs,
        "strategy": _strategy_refs(year, quarter, text),
        "historical_markets": _market_refs(year, text),
        "lessons": selected,
        "recent_episodes": recent,
        "total_lessons": len(lessons),
        "total_episodes": len(episodes),
    }


def _format_lesson(lesson: dict[str, Any]) -> list[str]:
    lines = [
        f"- **{lesson.get('id')} {lesson.get('title')}** "
        f"（{lesson.get('status')}，置信度 {lesson.get('confidence')}，证据 {len(lesson.get('evidence', []))} 条）",
        f"  - 触发：{lesson.get('trigger')}",
        f"  - 做法：{lesson.get('action')}",
    ]
    if lesson.get("avoid"):
        lines.append(f"  - 避免：{lesson.get('avoid')}")
    if str(lesson.get("source", "")).startswith("历史经验 "):
        lines.append(f"  - {lesson['source']} · " + "、".join(lesson.get("citations", [])))
    if lesson.get("tags"):
        lines.append(f"  - 标签：{', '.join(lesson['tags'])}")
    return lines


def render_retrieve_markdown(result: dict[str, Any]) -> str:
    out = [f"# 检索结果 Y{result['year']}Q{result['quarter']} · {result['phase'] or '通用'}", ""]
    out.append("## 先核对硬规则入口")
    if result["rules"]:
        for item in result["rules"]:
            out.append(f"- **{item['topic']}**：" + "；".join(f"`{p}`" for p in item.get("files", [])))
    else:
        out.append("- 未匹配到专题；操作前仍须读 `README.md` 与 `docs/operations.md`。")
    out.append("")
    if result.get("strategy"):
        out += ["## 历史案例（重新核算，不能代替本局规则和状态）", ""]
        for item in result["strategy"]:
            out.append(f"- **{item['topic']}** · `{item['file']}`  {item['check']}")
        out.append("")
    if result.get("historical_markets"):
        out += ["## 历史订单池（非本场预测，见 docs/strategy/global.md）", "",
                "| 产品 | 市场 | 订单数 | 件数 | 均价（万/件） | 现款单 | 双证单 |",
                "|---|---|---:|---:|---:|---:|---:|"]
        for row in result["historical_markets"]:
            fields = ("产品", "市场", "订单数", "件数", "加权均价", "现款单", "双认证")
            out.append("| " + " | ".join(row[k] for k in fields) + " |")
        out.append("")
    out.append("## 可复用经验（按相关度，候选仅供验证）")
    if result["lessons"]:
        for lesson in result["lessons"]:
            out.extend(_format_lesson(lesson))
    else:
        out.append("- 暂无匹配经验。可加 `--include-candidates` 查看待验证策略，操作前先核实本局规则。")
    out.append("")
    out.append("## 最近经验事件")
    if result["recent_episodes"]:
        for ep in result["recent_episodes"]:
            out.append(
                f"- {ep.get('id')} Y{ep.get('year')}Q{ep.get('quarter')} "
                f"[{ep.get('stage')}] {ep.get('summary')}"
            )
    else:
        out.append("- 尚无历史事件。")
    out.append("")
    return "\n".join(out)


def refresh_views() -> None:
    lessons = load_lessons()
    episodes = load_episodes()
    active = sorted(
        [x for x in lessons if x.get("status") == "active"],
        key=lambda x: (-float(x.get("confidence", 0)), str(x.get("id", ""))),
    )
    candidates = sorted(
        [x for x in lessons if x.get("status") == "candidate"],
        key=lambda x: (-float(x.get("confidence", 0)), str(x.get("id", ""))),
    )
    # 记忆卡：给对话 Agent 每步加载的短上下文
    card = [
        "# 自学习记忆卡",
        "",
        f"> 自动生成于 {_now()}；由 `memory.py` 维护，不要手改本文件。",
        "",
    ]
    history = _operating_history(episodes)
    if history:
        last = history[-1]
        card += [
            "## 当前进度",
            f"- 最近一步：{last.get('id')} · Y{last.get('year')}Q{last.get('quarter')} · {last.get('stage')}",
            f"- 摘要：{last.get('summary')}",
        ]
        if last.get("open_questions"):
            card.append("- 待确认：" + "；".join(str(x) for x in last["open_questions"]))
        card.append("")
    else:
        card += [
            "## 当前进度",
            "- 暂无本轮经营记录。先查实时状态与可用操作。示例和历史复盘不代表本轮进度。",
            "",
        ]
    card += [
        "## 每步固定动作",
        "1. 读实时状态与 `ops`，并检索本步相关规则入口与经验。",
        "2. 先核算现金/交期/风险，再执行单个操作；写操作后回读校验。",
        "3. 用 `memory.py record` 记录观察、决策、结果、验证与新教训。",
        "4. 用 `retrieve` 按主题找 `docs/strategy/` 的历史案例。加 `--include-candidates` 可对比候选，先复核本场参数。",
        "",
        "## 高置信度 active 经验（最多 12 条）",
    ]
    if active:
        for lesson in active[:12]:
            card.append(
                f"- [{lesson['id']}] **{lesson['title']}**（{lesson['confidence']}）：{lesson['action']}"
            )
    else:
        card.append("- 暂无。")
    card.append("")
    if candidates:
        card += ["## 待验证候选经验", ""]
        for lesson in candidates[:8]:
            card.append(f"- [{lesson['id']}] {lesson['title']}（{lesson['confidence']}）：{lesson['action']}")
        card.append("")
    card += ["## 最近事件", ""]
    if history:
        for ep in history[-MAX_CARD_EPISODES:]:
            card.append(f"- {ep.get('id')} Y{ep.get('year')}Q{ep.get('quarter')} [{ep.get('stage')}] {ep.get('summary')}")
    else:
        card.append("- 暂无。")
    card.append("")
    _atomic_write(CARD_PATH, "\n".join(card))

    # 经验手册：可查阅的完整 active 与 candidate 清单
    play = ["# 自学习经验手册", "", f"> 自动生成于 {_now()}；按标签和触发条件检索，勿替代硬规则。", ""]
    play.append("## Active 经验")
    if active:
        for lesson in active:
            play.extend(_format_lesson(lesson))
            if lesson.get("evidence"):
                play.append(f"  - 证据：{'; '.join(str(x) for x in lesson['evidence'][-3:])}")
    else:
        play.append("- 暂无。")
    play.append("")
    play.append("## Candidate 待验证经验")
    if candidates:
        for lesson in candidates:
            play.extend(_format_lesson(lesson))
            if lesson.get("evidence"):
                play.append(f"  - 证据：{'; '.join(str(x) for x in lesson['evidence'][-3:])}")
    else:
        play.append("- 暂无。")
    play.append("")
    _atomic_write(PLAYBOOK_PATH, "\n".join(play))
    status = {
        "updated_at": _now(),
        "episodes": len(episodes),
        "lessons": len(lessons),
        "active": len(active),
        "candidate": len(candidates),
        "retired": sum(1 for x in lessons if x.get("status") == "retired"),
        "latest_episode": episodes[-1].get("id") if episodes else None,
        "latest_operating_episode": history[-1].get("id") if history else None,
    }
    _atomic_write(STATUS_PATH, json.dumps(status, ensure_ascii=False, indent=2) + "\n")


def summary() -> dict[str, Any]:
    refresh_views()
    return _load_json(
        STATUS_PATH,
        {"episodes": 0, "lessons": 0, "active": 0, "candidate": 0, "retired": 0},
    )


def _read_payload(path: str | None, inline: str | None) -> dict[str, Any]:
    if path:
        raw = Path(path).read_text(encoding="utf-8")
    elif inline:
        raw = inline
    else:
        raw = sys.stdin.read()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("输入必须是 JSON 对象")
    return data


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("retrieve", help="检索本步相关规则入口与经验")
    r.add_argument("--year", type=int)
    r.add_argument("--quarter", type=int)
    r.add_argument("--phase", default="")
    r.add_argument("--tags", default="", help="逗号分隔标签")
    r.add_argument("--limit", type=int, default=8)
    r.add_argument("--include-candidates", action="store_true")
    r.add_argument("--json", action="store_true")

    rec = sub.add_parser("record", help="记录一步观察-决策-执行-验证-反思")
    rec.add_argument("--file", help="JSON 文件路径；省略则从 stdin 读取")
    rec.add_argument("--json", dest="json_text", help="内联 JSON")

    a = sub.add_parser("add-lesson", help="新增/合并一条经验")
    a.add_argument("--file", help="JSON 文件路径；省略则从 stdin 读取")
    a.add_argument("--json", dest="json_text", help="内联 JSON")

    u = sub.add_parser("update-lesson", help="更新经验状态/置信度/证据")
    u.add_argument("id")
    u.add_argument("--confidence", type=float)
    u.add_argument("--status", choices=sorted(VALID_STATUS))
    u.add_argument("--evidence")
    u.add_argument("--action")
    u.add_argument("--avoid")

    s = sub.add_parser("summary", help="查看统计并刷新派生文件")
    s.add_argument("--json", action="store_true")

    sub.add_parser("card", help="仅重建记忆卡/手册/状态")

    ls = sub.add_parser("list-lessons", help="列出结构化的经验条目")
    ls.add_argument("--status", choices=sorted(VALID_STATUS))
    ls.add_argument("--json", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "retrieve":
            tags = [x.strip() for x in args.tags.replace("，", ",").split(",") if x.strip()]
            result = retrieve(args.year, args.quarter, args.phase, tags, args.limit, args.include_candidates)
            print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else render_retrieve_markdown(result))
        elif args.cmd == "record":
            payload = _read_payload(args.file, args.json_text)
            print(json.dumps(record_episode(payload), ensure_ascii=False, indent=2))
        elif args.cmd == "add-lesson":
            payload = _read_payload(args.file, args.json_text)
            item, is_new = add_lesson(payload)
            refresh_views()
            print(json.dumps({"ok": True, "created": is_new, "lesson": item}, ensure_ascii=False, indent=2))
        elif args.cmd == "update-lesson":
            item = update_lesson(
                args.id,
                confidence=args.confidence,
                status=args.status,
                evidence=args.evidence,
                action=args.action,
                avoid=args.avoid,
            )
            refresh_views()
            print(json.dumps({"ok": True, "lesson": item}, ensure_ascii=False, indent=2))
        elif args.cmd == "summary":
            data = summary()
            print(json.dumps(data, ensure_ascii=False, indent=2) if args.json else
                  f"事件 {data.get('episodes',0)} 条，经验 {data.get('lessons',0)} 条"
                  f"（active {data.get('active',0)} / candidate {data.get('candidate',0)} / retired {data.get('retired',0)}）")
        elif args.cmd == "card":
            refresh_views()
            print(str(CARD_PATH))
        elif args.cmd == "list-lessons":
            items = load_lessons()
            if args.status:
                items = [x for x in items if x.get("status") == args.status]
            if args.json:
                print(json.dumps(items, ensure_ascii=False, indent=2))
            else:
                for x in items:
                    print(f"{x.get('id')} [{x.get('status')}] {x.get('confidence')} {x.get('title')} | {x.get('tags')}")
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
