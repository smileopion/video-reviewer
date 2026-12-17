#!/usr/bin/env python3
"""
Deterministic audit engine for the video-reviewer assistant.

Consumes a video observation manifest (structured JSON) or a free-text
description, scores six craft dimensions against the selected platform rubric,
maps a traffic tier, and returns a three-way verdict (pass / revise / reject).
The engine does not inspect pixels or audio itself; the observation record comes
from the reviewer's visual/listening review. The guard verdict is a hard gate.

Usage:
    python video_review_engine.py --json '{"opening_hook":true,"seconds":18}' --platform douyin
    python video_review_engine.py --file manifest.json --platform dongchedi --guard-verdict block
    python video_review_engine.py --text "开场提问抓人，双人对练自然，剪辑顺畅" --platform xiaohongshu
"""

import argparse
import json
import re
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
RUBRIC_PATH = SKILL_DIR / "assets" / "platform_rubric.json"

PLATFORM_ALIASES = {
    "抖音": "douyin", "douyin": "douyin", "dy": "douyin",
    "视频号": "shipinhao", "shipinhao": "shipinhao", "sph": "shipinhao",
    "小红书": "xiaohongshu", "xiaohongshu": "xhs", "xhs": "xiaohongshu", "红书": "xiaohongshu",
    "b站": "bilibili", "B站": "bilibili", "bilibili": "bilibili", "哔哩": "bilibili",
    "懂车帝": "dongchedi", "dongchedi": "dongchedi", "懂车": "dongchedi",
}

HOOK_MARKERS = ["钩子", "提问", "反差", "数字", "痛点", "开场", "前3秒", "前 3 秒"]
STRUCTURE_MARKERS = ["闭环", "完整", "冲突", "推进", "落点", "起承转合"]
ACTING_GOOD = ["自然", "到位", "神情", "对练", "状态在线", "有精神"]
ACTING_BAD = ["念稿", "生硬", "脱节", "背词", "萎靡", "摆拍"]
VISUAL_GOOD = ["构图", "景别", "运镜", "光影", "稳定", "连贯"]
VISUAL_BAD = ["越轴", "跳轴", "乱晃", "裁切", "糊掉", "背景抢主体"]
EDIT_GOOD = ["衔接", "卡点", "顺畅", "同步", "节奏紧凑"]
EDIT_BAD = ["错帧", "跳帧", "拖沓", "静音", "爆音", "转场滥用", "废话镜头"]
CRAFT_BAD = ["模糊", "过曝", "欠曝", "噪点", "水印", "偏色", "变形", "字幕错位"]
ASPECT_PATTERNS = ["9:16", "16:9", "3:4", "1:1", "4:3"]


def load_rubric() -> dict:
    return json.loads(RUBRIC_PATH.read_text(encoding="utf-8"))


def resolve_platform(name: str, rubric: dict) -> str:
    key = (name or "").strip().lower()
    alias = PLATFORM_ALIASES.get(key) or PLATFORM_ALIASES.get((name or "").strip())
    if alias in rubric["platforms"]:
        return alias
    if key in rubric["platforms"]:
        return key
    return "generic"


def _as_bool(value, default=None):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes", "是"}


def _as_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_manifest(text: str) -> dict:
    text = (text or "").strip()
    if not text:
        return {}
    try:
        loaded = json.loads(text)
        if isinstance(loaded, dict):
            return loaded
    except json.JSONDecodeError:
        pass
    return {"_free_text": text}


def extract_profile(manifest: dict, platform_cfg: dict) -> dict:
    free = manifest.get("_free_text", "") or ""
    topic_fields = " ".join(str(manifest.get(k, "")) for k in
                            ("subject", "topic", "notes", "title", "dialogue"))
    blob = " ".join([free, topic_fields])

    aspect = str(manifest.get("aspect", "")).strip()
    if not aspect:
        for pat in ASPECT_PATTERNS:
            if pat in blob:
                aspect = pat
                break

    seconds = _as_int(manifest.get("seconds"), None)
    if seconds is None:
        m = re.search(r"(\d+)\s*秒", blob)
        if m:
            seconds = int(m.group(1))

    lo, hi = platform_cfg["expected_seconds"]
    seconds_match = None
    if seconds is not None:
        seconds_match = lo <= seconds <= hi

    aspect_match = aspect in platform_cfg["expected_aspects"] if aspect else None
    audience_hits = [w for w in platform_cfg.get("audience_keywords", []) if w in blob]

    return {
        "opening_hook": _as_bool(manifest.get("opening_hook"), None),
        "structure_complete": _as_bool(manifest.get("structure_complete"), None),
        "acting_natural": _as_bool(manifest.get("acting_natural"), None),
        "composition_ok": _as_bool(manifest.get("composition_ok"), None),
        "camera_coherent": _as_bool(manifest.get("camera_coherent"), None),
        "edit_smooth": _as_bool(manifest.get("edit_smooth"), None),
        "pacing_ok": _as_bool(manifest.get("pacing_ok"), None),
        "audio_ok": _as_bool(manifest.get("audio_ok"), True),
        "subtitles_ok": _as_bool(manifest.get("subtitles_ok"), True),
        "quality": str(manifest.get("quality", "")).strip().lower(),
        "seconds": seconds,
        "aspect": aspect,
        "seconds_match": seconds_match,
        "aspect_match": aspect_match,
        "audience_hits": audience_hits,
        "free_text": free,
        "signals": {
            "hook": [w for w in HOOK_MARKERS if w in blob],
            "structure": [w for w in STRUCTURE_MARKERS if w in blob],
            "acting_good": [w for w in ACTING_GOOD if w in blob],
            "acting_bad": [w for w in ACTING_BAD if w in blob],
            "visual_good": [w for w in VISUAL_GOOD if w in blob],
            "visual_bad": [w for w in VISUAL_BAD if w in blob],
            "edit_good": [w for w in EDIT_GOOD if w in blob],
            "edit_bad": [w for w in EDIT_BAD if w in blob],
            "craft_bad": [w for w in CRAFT_BAD if w in blob],
        },
    }


def score_dimensions(profile: dict, platform_cfg: dict) -> dict:
    s = profile["signals"]
    scores: dict[str, dict] = {}

    # narrative
    hook = profile["opening_hook"] is True or bool(s["hook"])
    structure = profile["structure_complete"] is True or bool(s["structure"])
    if hook and structure:
        scores["narrative"] = {"score": 82, "note": "开场有钩子，行动线完整、结尾闭环"}
    elif hook or structure:
        scores["narrative"] = {"score": 66, "note": "叙事有基础，但开场或收尾存在短板"}
    else:
        scores["narrative"] = {"score": 52, "note": "开场铺垫长或行动线不清，缺少起伏与落点"}

    # directing
    if profile["acting_natural"] is True or s["acting_good"]:
        scores["directing"] = {"score": 80, "note": "人物状态到位，动作动机自然，双人配合顺畅"}
    elif profile["acting_natural"] is False or s["acting_bad"]:
        scores["directing"] = {"score": 52, "note": f"表演问题：{', '.join(s['acting_bad']) or '生硬/脱节'}"}
    else:
        scores["directing"] = {"score": 66, "note": "表演基本成立，情绪与投入度可再加强"}

    # visual
    visual_bad = s["visual_bad"]
    good = profile["composition_ok"] is not False and profile["camera_coherent"] is not False
    if good and not visual_bad:
        scores["visual"] = {"score": 80, "note": "景别合适、机位连贯，主体与细节可读"}
    elif visual_bad:
        scores["visual"] = {"score": 52, "note": f"画面问题：{', '.join(visual_bad)}"}
    else:
        scores["visual"] = {"score": 66, "note": "视听基本成立，构图或运镜可再优化"}

    # editing
    edit_bad = s["edit_bad"]
    smooth = profile["edit_smooth"] is not False and profile["pacing_ok"] is not False
    if smooth and not edit_bad:
        scores["editing"] = {"score": 80, "note": "衔接顺畅、节奏匹配平台，声画同步"}
    elif edit_bad:
        scores["editing"] = {"score": 52, "note": f"剪辑问题：{', '.join(edit_bad)}"}
    else:
        scores["editing"] = {"score": 64, "note": "剪辑可用，个别镜头衔接或节奏可收紧"}

    # craft
    craft_bad = s["craft_bad"]
    low = profile["quality"] in {"low", "bad", "blur"} or craft_bad or not profile["audio_ok"] or not profile["subtitles_ok"]
    if profile["quality"] == "high" and not low:
        scores["craft"] = {"score": 82, "note": "画面清晰、收音干净、曝光色彩与字幕正常"}
    elif low:
        scores["craft"] = {"score": 50, "note": f"技术问题：{', '.join(craft_bad) or '模糊/收音/字幕异常'}"}
    else:
        scores["craft"] = {"score": 68, "note": "技术达标，个别清晰度或光线可提升"}

    # fit
    kw = platform_cfg.get("audience_keywords", [])
    fit_ok = profile["aspect_match"] is not False and profile["seconds_match"] is not False
    if not kw:
        scores["fit"] = {"score": 72, "note": "通用平台，按均衡口径判断"}
    elif len(profile["audience_hits"]) >= 2 and fit_ok:
        scores["fit"] = {"score": 80, "note": f"垂类/受众词命中：{', '.join(profile['audience_hits'])}"}
    elif len(profile["audience_hits"]) == 1:
        scores["fit"] = {"score": 64, "note": "受众词命中较少，人群贴合度待加强"}
    else:
        scores["fit"] = {"score": 50, "note": "未见该平台受众/垂类关键词，存在人群错位风险"}

    return scores


def composite_score(scores: dict, weights: dict) -> float:
    total = sum(scores[d]["score"] * weights[d] for d in weights)
    return round(total, 1)


def tier_for(composite: float, tiers: list[dict]) -> dict:
    for tier in tiers:
        if composite >= tier["min"]:
            return tier
    return tiers[-1]


def decide(composite: float, scores: dict, rubric: dict, guard_verdict: str) -> tuple[str, list[str]]:
    d = rubric["decision"]
    blockers: list[str] = []
    if scores["narrative"]["score"] < 60:
        blockers.append("叙事弱：开场留人不足或行动线不清")
    if scores["directing"]["score"] < 60:
        blockers.append("表演脱节：人物状态/动机不自然")
    if scores["visual"]["score"] < 60:
        blockers.append("视听问题：主体、机位或细节可读度不足")
    if scores["editing"]["score"] < 60:
        blockers.append("剪辑拖沓或衔接生硬，声画不同步")
    if scores["craft"]["score"] < 60:
        blockers.append("画质技术不达标（模糊/收音/字幕/水印等）")
    if scores["fit"]["score"] < 55:
        blockers.append("平台/人群契合不足，存在错位风险")

    if guard_verdict == "block":
        return "reject", ["命中合规硬伤，按守卫结论打回，不做流量美化"] + blockers
    if composite < d["reject_below"]:
        return "reject", blockers or ["综合分低于打回阈值，自然流量风险高"]
    if composite < d["pass_min"]:
        return "revise", blockers or ["综合分处于观察区间，需针对性优化"]
    if blockers:
        return "revise", blockers
    return "pass", []


def review(text: str, platform: str, guard_verdict: str = "pass") -> dict:
    rubric = load_rubric()
    plat_key = resolve_platform(platform, rubric)
    plat_cfg = rubric["platforms"][plat_key]
    manifest = parse_manifest(text)
    profile = extract_profile(manifest, plat_cfg)
    scores = score_dimensions(profile, plat_cfg)
    composite = composite_score(scores, plat_cfg["weights"])
    tier = tier_for(composite, rubric["tiers"])
    verdict, blockers = decide(composite, scores, rubric, guard_verdict)

    strengths = [f"{dim}: {scores[dim]['note']}" for dim in scores if scores[dim]["score"] >= 78]
    suggestions = _suggestions(scores, plat_key)

    return {
        "platform": plat_key,
        "platform_label": plat_cfg["label"],
        "composite": composite,
        "tier": tier["id"],
        "tier_label": tier["label"],
        "verdict": verdict,
        "dimensions": scores,
        "strengths": strengths,
        "blockers": blockers,
        "suggestions": suggestions,
        "profile": profile,
        "disclaimer": "档位与分数为基于成片要素的预估倾向，不代表真实曝光或流量保证。",
    }


def _suggestions(scores: dict, plat_key: str) -> list[str]:
    tips = []
    if scores["narrative"]["score"] < 60:
        tips.append("把问题/反差/痛点提到开场，补清行动线与结尾落点，删掉重复铺垫")
    if scores["directing"]["score"] < 60:
        tips.append("调整人物神情语气与动作动机，多用双人问答对练，减少念稿感")
    if scores["visual"]["score"] < 60:
        tips.append("校正景别与机位，消除越轴晃动，保证关键部位清晰可读")
    if scores["editing"]["score"] < 60:
        tips.append("收紧拖沓镜头，理顺动作/情绪衔接，对齐声画与字幕节奏")
    if scores["craft"]["score"] < 60:
        tips.append("更换清晰素材，校正收音/曝光/色彩，去除水印与字幕错位")
    if scores["fit"]["score"] < 60:
        tips.append(f"补足{plat_key}受众关心的话题与画幅时长，或考虑更换更匹配的平台")
    return tips


def main() -> int:
    parser = argparse.ArgumentParser(description="Video-reviewer audit engine")
    parser.add_argument("--text", help="Observation manifest JSON or free-text description")
    parser.add_argument("--file", help="File containing the manifest / description")
    parser.add_argument("--platform", default="generic", help="Target platform key or label")
    parser.add_argument("--guard-verdict", default="pass",
                        choices=["pass", "review", "block", "error"])
    args = parser.parse_args()

    if args.file:
        text = Path(args.file).read_text(encoding="utf-8")
    elif args.text is not None:
        text = args.text
    else:
        text = sys.stdin.read()

    report = review(text, args.platform, args.guard_verdict)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
