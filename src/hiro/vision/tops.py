"""TOPS（初星プロデューサー等級試験，主数据内部名 Refine）全流程画面识别（零 LLM，SIMD OCR + 像素判据 + 卡格图库）。

覆盖入口、编成确认、开局与课后報酬受取（含再抽選）、レッスン选课与局内/结算、
セットアップ（100P 商店：体力回復、001 定制、删卡、强化、买饮料/卡）、試験局内（2 列 1st/2nd 名次条）与结算/再挑戦、
突破ボーナス（含再抽選及删卡/免费多卡定制子弹窗）、スキルカード入れ替え（含确认框）、通关最终等级结算页，
以及「TOPSデータの破棄」硬红线弹窗识别。
"""

from __future__ import annotations

import re
from typing import Any

from hiro.state.tops_routes import BUTTONS
from hiro.vision.classify import PageHit, classify
from hiro.vision.digits import read_number
from hiro.vision.ocr import Text, screen_texts

import cv2
import numpy as np
from cv2.typing import MatLike

# ---- TOPS 試験顶部 2 列名次条（左对齐 LEFT=215，1st 与 2nd 之间有 13px 分隔白线）
RANK_LEFT = 215
RANK_ME_W = 127
RANK_NPC_W = 69
RANK_GAP = 2
RANK_DIVIDER = 13
RANK_SCORE_Y = (126, 168)

# ---- 常用固定点击位置（720x1280 逻辑坐标，全部经 shots/00001..03731 真帧核对）
REWARD_SLOTS = ((150, 850), (360, 850), (570, 850))
REWARD_REROLLS = ((164, 758), (373, 758), (583, 758))
REWARD_ACCEPT = (358, 1090)

BREAKTHROUGH_SLOTS = ((239, 875), (378, 875), (516, 875))
BREAKTHROUGH_REROLLS = ((239, 778), (378, 778), (516, 778))
BREAKTHROUGH_ACCEPT = (358, 1094)

LESSON_VO_POS = (196, 1025)
LESSON_DA_POS = (359, 1025)
LESSON_VI_POS = (522, 1025)

SETUP_CARD_SLOTS = ((135, 580), (285, 580), (435, 580), (585, 580))
SETUP_DRINK_SLOTS = ((140, 770), (290, 770), (440, 770), (590, 770))
SETUP_ENHANCE_BTN = (106, 935)
SETUP_DELETE_BTN = (279, 935)
SETUP_CUSTOM_BTN = (462, 935)
SETUP_HEAL_OPEN_BTN = (634, 935)
SETUP_HEAL_POPUP_MAXHP = (407, 745)
SETUP_HEAL_POPUP_RECOVER = (582, 756)
SETUP_REFRESH_BTN = (130, 1063)
SETUP_EXCHANGE_BTN = (379, 1085)

CUSTOM_MENU_COLS = ((140, 935), (358, 935), (578, 935))


def tops_ranking_layout(me: int) -> list[tuple[int, int, int]]:
    """TOPS 試験 2 列名次条 [(rank, left, right)]：me 为 1 或 2。"""
    w1 = RANK_ME_W if me == 1 else RANK_NPC_W
    w2 = RANK_ME_W if me == 2 else RANK_NPC_W
    c1 = (1, RANK_LEFT, RANK_LEFT + w1)
    c2_left = RANK_LEFT + w1 + RANK_GAP + RANK_DIVIDER
    c2 = (2, c2_left, c2_left + w2)
    return [c1, c2]


def _recheck_truncated_lead(img: MatLike, first: int, second: int) -> int | None:
    """第一名低于第二名时，用两个裁剪框复核被特效截断的首尾数字。"""
    from hiro.vision.digits import read_dddd

    _, left, right = tops_ranking_layout(1)[0]
    y1, y2 = RANK_SCORE_Y
    wider = read_dddd(img, (left + 3, y1, right + 18, y2))
    if wider is None or wider < second or first <= 0:
        return None
    if not (str(wider).startswith(str(first)) or str(wider).endswith(str(first))):
        return None
    tighter = read_dddd(img, (left + 5, y1 + 4, right + 13, y2 - 3))
    return wider if tighter == wider else None


def read_tops_ranking(img: MatLike) -> dict[str, Any] | None:
    """读取 TOPS 試験 2 列名次条 → {my_rank, my_score, rival_score, scores}；不是名次条时返回 None。"""
    from hiro.vision import tower

    if not isinstance(img, np.ndarray) or img.ndim != 3 or img.shape[0] < 200:
        return None
    hsv = cv2.cvtColor(img[:170], cv2.COLOR_BGR2HSV)
    lay1, lay2 = tops_ranking_layout(1), tops_ranking_layout(2)
    div1 = tower._divider_line(hsv, lay1[0][2], lay1[1][1])
    div2 = tower._divider_line(hsv, lay2[0][2], lay2[1][1])
    if div1 == div2:
        # 真 2 列名次条只在 1st 与 2nd 之间的唯一一道 13px 缝里有竖白线；两个都中（卡牌预览白框）或都没中（レッスン）都不是名次条
        return None
    me = 1 if div1 else 2
    l_me = lay1[0] if me == 1 else lay2[1]
    wf = tower._white_frame(hsv, l_me[1], l_me[2])
    cy = tower._cyan(hsv, l_me[1], l_me[2])
    if wf < 0.75 and cy < 0.14:
        return None
    y1, y2 = RANK_SCORE_Y
    scores: list[int | None] = []
    for r, left, right in tops_ranking_layout(me):
        if r == me:
            # 严禁往左越过 left（me=2 时左边界紧贴竖白框线，越界会把竖白线误读成前导数字 '1'，如 91,217 -> 191,217！）
            box = (left + 3, y1, min(720, right + 18), y2)
        else:
            # 1st 为 NPC 时右缘紧挨分隔线（x≈297），不跨过分隔白线免得数字被截断
            r_lim = left + 81 if r == 1 else left + 86
            box = (left + 6, y1, min(720, r_lim), y2)
        scores.append(read_number(img, box))
    if scores[0] is not None and scores[1] is not None and scores[0] < scores[1]:
        # 1st 分数不可能小于 2nd；我方领先时也可能漏掉部分数字。
        if me == 2:
            scores[0] = None
        else:
            corrected = _recheck_truncated_lead(img, scores[0], scores[1])
            if corrected is not None:
                scores[0] = corrected
            else:
                scores[1] = None
    my_score = scores[me - 1]
    rival_score = scores[1 if me == 1 else 0]
    return {"my_rank": me, "my_score": my_score, "rival_score": rival_score, "scores": scores}


def _enhance_price(texts, *, grid=False):
    # 只读强化按钮的价签，避免读到相邻的删除价或剩余次数。
    x, y = (514, 1200) if grid else (110, 956)
    prices = {
        int(_clean(t.text))
        for t in texts
        if abs(t.rect.center.x - x) <= 48
        and abs(t.rect.center.y - y) <= 16
        and re.fullmatch(r"(?:50|100|150|200)", _clean(t.text))
    }
    return prices.pop() if len(prices) == 1 else None


def _clean(s: str) -> str:
    text = (s or "").replace(" ", "").replace("\u3000", "").strip()
    # Apple Vision 会把比赛入口的斜体标识读成 ToPS。
    return re.sub("tops", "TOPS", text, flags=re.IGNORECASE)


def _parse_int(s: str) -> int | None:
    m = re.search(r"\d[\d,]*", (s or "").replace(".", ","))
    return int(m.group(0).replace(",", "")) if m else None


def _find_btn(texts: list[Text], label: str, *, min_y: int = 0, max_y: int = 1280) -> tuple[int, int] | None:
    exact: tuple[int, int] | None = None
    fuzzy: tuple[int, int] | None = None
    for t in texts:
        cy = t.rect.center.y
        if not (min_y <= cy <= max_y):
            continue
        s = _clean(t.text)
        if s == label:
            exact = (int(t.rect.center.x), int(cy))
            break
        if label in s and len(s) <= len(label) + 3 and fuzzy is None:
            fuzzy = (int(t.rect.center.x), int(cy))
    return exact or fuzzy


def read_tops_header(texts: list[Text]) -> dict[str, Any]:
    """解析セクション顶栏公共信息：section (1..10)、hp、max_hp、p_points、tickets。"""
    out: dict[str, Any] = {}
    for t in texts:
        s = _clean(t.text)
        cx, cy = t.rect.center.x, t.rect.center.y
        if cy < 100 and (m := re.search(r"セクション(\d+)", s)):
            out["section"] = int(m.group(1))
        if cy < 120 and 280 <= cx <= 480 and (m := re.fullmatch(r"[♥❤]?\ufe0f?(\d+)/(\d+)", s)):
            hp_v, mhp_v = int(m.group(1)), int(m.group(2))
            if 10 <= mhp_v <= 150 and 0 <= hp_v <= mhp_v:
                out["hp"], out["max_hp"] = hp_v, mhp_v
        if 95 <= cy <= 160 and 350 <= cx <= 465 and re.fullmatch(r"\d+", s):
            out["p_points"] = int(s)
        if 1030 <= cy <= 1085 and 530 <= cx <= 660 and re.fullmatch(r"\d+", s):
            out["tickets"] = int(s)
    return out


def read_lesson_hud(img: MatLike, texts: list[Text] | None = None) -> dict[str, Any]:
    """读取 TOPS レッスン局内 HUD：remaining、clear_remain、perfect_remain、clear_done、perfect_done。"""
    texts = screen_texts(img, (0, 20, 720, 210)) if texts is None else texts
    out: dict[str, Any] = {
        "remaining": None,
        "clear_remain": None,
        "perfect_remain": None,
        "clear_done": False,
        "perfect_done": False,
    }
    clear_y = perf_y = None
    for t in texts:
        s = _clean(t.text)
        cx, cy = t.rect.center.x, t.rect.center.y
        if 65 <= cy <= 115 and 50 <= cx <= 160 and re.fullmatch(r"\d+", s):
            out["remaining"] = int(s)
        # 课程右侧爱心和护盾与考试的名次栏位置不同。
        if 575 <= cx <= 620 and 176 <= cy <= 202 and re.fullmatch(r"\d{1,2}", s):
            out["hp"] = int(s)
        if 645 <= cx <= 680 and 137 <= cy <= 164 and re.fullmatch(r"\d{1,3}", s):
            out["genki"] = int(s)
        if "CLEARまで" in s:
            clear_y = cy
        elif "PERFECTまで" in s:
            perf_y = cy
            out["clear_done"] = True
        elif s == "PERFECT" and 80 <= cy <= 200:
            out["clear_done"] = True
            out["perfect_done"] = True
            out["clear_remain"] = 0
            out["perfect_remain"] = 0
    for t in texts:
        s = _clean(t.text)
        cx, cy = t.rect.center.x, t.rect.center.y
        if 250 <= cx <= 470 and re.fullmatch(r"[\d,]+", s):
            val = int(s.replace(",", ""))
            if clear_y is not None and 15 <= cy - clear_y <= 65:
                out["clear_remain"] = val
            elif perf_y is not None and 15 <= cy - perf_y <= 65:
                out["perfect_remain"] = val
                out["clear_remain"] = 0
    # 小号护盾数字在亮背景上容易漏读，只补读缺失字段。
    if img is not None and out["remaining"] is not None and (out["clear_done"] or clear_y is not None):
        for key, region in (("hp", (569, 166, 631, 212)), ("genki", (636, 128, 696, 175))):
            if key in out:
                continue
            x1, y1, x2, y2 = region
            crop = cv2.resize(img[y1:y2, x1:x2], None, fx=3, fy=3)
            digits = [_clean(t.text) for t in screen_texts(crop) if re.fullmatch(r"[0-9]{1,3}", _clean(t.text))]
            if len(digits) == 1:
                out[key] = int(digits[0])
    # PERFECT 横幅遮住爱心数字，局部 OCR 会把横幅边缘识别为 1。
    if out["perfect_done"]:
        out.pop("hp", None)
    return out


def lesson_ended(img: object) -> bool:
    """TOPS レッスン是否结束：出现底部「次へ / 再挑戦 / TOPS終了 / 受け取る」(y>1060)，或已进入報酬受取 / セットアップ / 最终结算。
    注意：选中手牌预览效果时 CLEARまで / PERFECTまで 会被遮挡，绝不能仅凭没有 CLEARまで 判结束！"""
    if not isinstance(img, np.ndarray):
        return False
    bot = screen_texts(img, (0, 1060, 720, 170))
    if any(any(w in _clean(t.text) for w in ("次へ", "受け取る", "再挑戦", "TOPS終了")) for t in bot):
        return True
    top = screen_texts(img, (0, 80, 360, 160))
    return any(any(w in _clean(t.text) for w in ("報酬受取", "セットアップ", "合計TOPSスコア")) for t in top)


def exam_ended(img: object) -> bool:
    """TOPS 試験是否结束：进入試験結果页（突破 / TOPS終了 + 次へ/再挑戦）、突破ボーナス页或最终等级结算页。"""
    if not isinstance(img, np.ndarray):
        return False
    from hiro.vision import hif
    from hiro.vision.tower import TURNS_MIN

    if hif._match(img, "hif_exam_remaining_turns", (0, 0, 160, 45))[0] >= TURNS_MIN:
        return False
    hit = tops_classify(img)
    return hit.name in (
        "TOPS_EXAM_RESULT",
        "TOPS_LESSON_RESULT",
        "TOPS_MISSION",
        "TOPS_REWARD",
        "TOPS_SETUP",
        "TOPS_RETRY_CONFIRM",
        "TOPS_BREAKTHROUGH",
        "TOPS_FINAL_RESULT",
        "TOPS_CARD_SWAP",
    )


def read_reward_slot_detail(img: MatLike) -> dict[str, Any]:
    """点选報酬受取某一格后，读取上方两项奖励的名字与效果文本（y=210..650）。"""
    texts = screen_texts(img, (35, 210, 650, 445))
    top_lines: list[tuple[int, int, str]] = []
    bot_lines: list[tuple[int, int, str]] = []
    for t in sorted(texts, key=lambda x: (x.rect.center.y, x.rect.x1)):
        s = t.text.strip()
        if not s or "受け取る報酬" in s:
            continue
        cy = int(t.rect.center.y)
        if cy < 455:
            top_lines.append((cy, int(t.rect.x1), s))
        else:
            bot_lines.append((cy, int(t.rect.x1), s))

    def _pack(lines: list[tuple[int, int, str]]) -> dict[str, str]:
        if not lines:
            return {"name": "", "desc": "", "raw": ""}
        # 第一行（y 最小）通常是卡名 / 道具名 / 饮料名
        y0 = lines[0][0]
        name = "".join(s for y, _, s in lines if abs(y - y0) <= 14).strip()
        desc = " ".join(s for y, _, s in lines if y - y0 > 14).strip()
        return {"name": name, "desc": desc, "raw": f"{name} {desc}".strip()}

    a, b = _pack(top_lines), _pack(bot_lines)
    return {"items": [a, b], "raw": f"{a['raw']} | {b['raw']}".strip(" |")}


def read_breakthrough_slot_detail(img: MatLike) -> dict[str, str]:
    """点选突破ボーナス某一格后，读取中部效果说明框（y=360..825，完整覆盖 018 集中効果を3倍適用等长多行条目）。"""
    texts = screen_texts(img, (35, 360, 650, 465))
    lines = []
    for t in sorted(texts, key=lambda x: (x.rect.center.y, x.rect.x1)):
        raw_t = t.text.strip()
        cl = _clean(raw_t)
        if not cl or "受け取る突破ボーナス" in cl:
            continue
        if cl in ("受け取る", "再抽選") or re.fullmatch(r"あと\d+回", cl):
            continue
        lines.append(raw_t)
    raw = " ".join(lines)
    return {"text": raw, "clean": _clean(raw)}


def read_card_swap_grids(img: MatLike) -> dict[str, list[dict[str, Any]]]:
    """スキルカード入れ替え页：左半屏所持卡（2 列 x≈118,256）、右半屏サブ卡（2 列 x≈464,603），定位每张卡中心并用 card_db 认卡。"""
    from hiro.vision import deck

    def _half(region: tuple[int, int, int, int], col_xs: tuple[int, int]) -> list[dict[str, Any]]:
        marks = deck._marks(img, region)
        out: list[dict[str, Any]] = []
        seen: list[tuple[int, int]] = []
        for mx, my in marks:
            x, y = mx - 51, my - 100
            cx, cy = x + 59, y + 59
            if cy < 440 or y < region[1] - 10 or y + 118 > region[3] + 15:
                continue
            if not any(abs(cx - tx) <= 22 for tx in col_xs):
                continue
            if any(abs(cx - sx) < 35 and abs(cy - sy) < 35 for sx, sy in seen):
                continue
            seen.append((cx, cy))
            crop = img[max(0, y) : min(1280, y + 118), max(0, x) : min(720, x + 118)]
            if crop.size:
                v_mean = float(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)[:, :, 2].mean())
                dimmed = v_mean < deck.DIM_V_MAX
                gain = min(deck.DIM_GAIN_MAX, deck.DIM_TARGET_V / max(v_mean, 1.0))
                look = cv2.convertScaleAbs(crop, alpha=gain) if dimmed else crop
                card = deck._dimmed_card(crop, gain, deck.match_grid_card) if dimmed else deck.match_grid_card(crop)
            else:
                look = crop
                card = None
            up = deck._clamp_upgrade(card._id, deck._plus(look)) if card is not None else None
            cust = deck._customized(look) if card is not None else False
            out.append(
                {
                    "index": len(out),
                    "card_id": card._id if card else None,
                    "name": card.name if card else None,
                    "upgrade": up,
                    "customized": cust,
                    "center": (int(cx), int(cy)),
                    "rect": (int(x), int(y), 118, 118),
                }
            )
        return out

    return {
        "owned": _half((20, 260, 345, 1040), (118, 256)),
        "sub": _half((365, 280, 700, 1040), (464, 603)),
    }


def read_card_swap_confirm(img: MatLike, texts: list[Text] | None = None) -> dict[str, Any]:
    """解析スキルカード入れ替え確認弹窗：换出卡名/效果、换入卡名/效果、決定与キャンセル坐标。"""
    texts = screen_texts(img) if texts is None else texts
    out_name = in_name = ""
    out_lines: list[str] = []
    in_lines: list[str] = []
    for t in sorted(texts, key=lambda x: (x.rect.center.y, x.rect.x1)):
        s = t.text.strip()
        cy, cx = t.rect.center.y, t.rect.center.x
        if 170 <= cy <= 265 and "入れ替えますか" in _clean(s):
            m = re.search(r"^(.+?)と(.+?)を入れ替えますか", _clean(s))
            if m:
                out_name = out_name or m.group(1)
                in_name = in_name or m.group(2)
        elif 280 <= cy <= 368 and cx >= 165 and not out_name and "所持スキル" not in s:
            out_name = s
        elif 356 <= cy <= 620 and cx >= 165:
            out_lines.append(s)
        elif 685 <= cy <= 765 and cx >= 165 and not in_name and "サブスキル" not in s:
            in_name = s
        elif 751 <= cy <= 935 and cx >= 165:
            in_lines.append(s)
    return {
        "out_name": out_name,
        "out_desc": " ".join(out_lines),
        "in_name": in_name,
        "in_desc": " ".join(in_lines),
        "cancel": _find_btn(texts, "キャンセル", min_y=1080) or (211, 1159),
        "confirm": _find_btn(texts, "決定", min_y=1080) or (522, 1159),
    }


def _selected_idol(texts: list[Text]) -> str | None:
    from hiro.vision.tops_opening import selected_idol

    return selected_idol("".join(t.text for t in texts if 72 <= t.rect.center.y <= 170 and t.rect.center.x >= 365))


def read_final_grade(img: np.ndarray) -> int | None:
    """分离结算页的大号彩色数字，去掉相邻的「級」字和背景。"""
    from hiro.vision.ocr import engine, ocr

    if img.shape != (1280, 720, 3):
        return None
    _, saturation, value = cv2.split(cv2.cvtColor(img[275:780, 75:645], cv2.COLOR_BGR2HSV))
    mask = ((saturation > 96) | (value < 169)).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((11, 11), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    digits = [i for i in range(1, n) if 305 < stats[i, cv2.CC_STAT_HEIGHT] < 480]
    if len(digits) not in (1, 2):
        return None
    binary = cv2.cvtColor(255 - np.isin(labels, digits).astype(np.uint8) * 255, cv2.COLOR_GRAY2BGR)
    # 一位等级和 10 级的字形数量不同。两种缩放结果不一致时保留未知。
    grade = None
    # Apple Vision 在 0.2 倍图上读出 10 的置信度仅 0.5，保留双尺度和置信度校验。
    for scale in (0.4 if engine() == "vision" else 0.2, 1.0):
        words = ocr(binary, scale=scale)
        if len(words) != 1:
            return None
        text, confidence = words[0]
        if confidence < 0.9 or not re.fullmatch(r"10|[1-9]", text) or len(text) != len(digits):
            return None
        if grade is not None and grade != int(text):
            return None
        grade = int(text)
    return grade


def tops_classify(img: object) -> PageHit:
    """TOPS 专用判页：先用像素/局部模板识别高速战斗帧，再对非战斗帧用 SIMD OCR 精确识别所有 TOPS 页面，
    彻底避免報酬受取 / 突破ボーナス被误判成 SELECT_DRINK、换卡提示被误判成 commu、試験結果被误判成 unknown。"""
    from hiro.vision import card_move, hif
    from hiro.vision.tower import TURNS_MIN

    if not isinstance(img, np.ndarray) or img.ndim != 3:
        return classify(img)

    # 1. 局内技能卡移动页（「手札へ移動」等）：必须最先判
    if card_move.is_card_move(img):
        return PageHit("EXAM_CARD_MOVE", "card_move", fields={"title": card_move.title(img)})

    if card_move.tops_alpha_pair(img):
        return PageHit("EXAM_CARD_MOVE", "tops_alpha_pair", fields={"title": "選択"})

    # 2. 試験局内高速路径：左上「残りターン」模板命中 + 非课程 HUD + 2 列名次条可读
    if hif._match(img, "hif_exam_remaining_turns", (0, 0, 160, 45))[0] >= TURNS_MIN:
        top_hud_txt = "".join(_clean(t.text) for t in screen_texts(img, (150, 25, 430, 195)))
        if "CLEAR" in top_hud_txt or "PERFECT" in top_hud_txt:
            return PageHit("TOPS_LESSON", "template+lesson_hud", fields=read_lesson_hud(img))
        if (rk := read_tops_ranking(img)) is not None:
            return PageHit("TOPS_EXAM", "template+ranking", fields=rk)

    # 3. 整帧 SIMD OCR（约 40-70ms）精确区分所有 TOPS 流程页与弹窗
    texts = screen_texts(img)
    joined = " ".join(_clean(t.text) for t in texts)
    hdr = read_tops_header(texts)

    # ---- 硬红线：他端存档破棄弹窗，绝不点開始！
    if "TOPSデータの破棄" in joined or ("破棄" in joined and "TOPS" in joined and "他の端末" in joined):
        return PageHit(
            "TOPS_DATA_DISCARD",
            "ocr",
            fields={"cancel": _find_btn(texts, "キャンセル", min_y=600)},
        )

    # ---- 中断再開弹窗（有リタイア字样但只点再開する）
    if "TOPS再開" in joined and "再開する" in joined:
        return PageHit(
            "TOPS_RESUME",
            "ocr",
            fields={"resume": _find_btn(texts, "再開する", min_y=950)},
        )

    # ---- スキルカード選択確認弹窗（ミニホワイトボード等未选满 3 张时弹出：上限まで選択せず実行しますか？）
    if "スキルカード選択確認" in joined or ("上限まで選択せず" in joined and "決定" in joined):
        return PageHit(
            "TOPS_CARD_SELECT_CONFIRM",
            "ocr",
            fields={
                "dont_show": None,
                "confirm": _find_btn(texts, "決定", min_y=1080) or (523, 1159),
            },
        )

    if "セットアップ終了確認" in joined and "試験へ進みますか" in joined:
        return PageHit(
            "TOPS_SETUP_EXIT_CONFIRM",
            "ocr",
            fields={"next_pos": _find_btn(texts, "次へ", min_y=1080)},
        )

    # ---- 再抽選確認弹窗
    if "再抽選確認" in joined or (
        "再抽選チケット" in joined and "決定" in joined and "キャンセル" in joined and "次回以降表示しない" in joined
    ):
        return PageHit(
            "TOPS_REROLL_CONFIRM",
            "ocr",
            fields={
                "dont_show": _find_btn(texts, "次回以降表示しない", min_y=850) or (235, 1000),
                "confirm": _find_btn(texts, "決定", min_y=1080) or (522, 1159),
                "cancel": _find_btn(texts, "キャンセル", min_y=1080) or (211, 1159),
            },
        )

    # ---- 再挑戦チケット消費確認弹窗（点「再挑戦」后弹出的二级确认框：キャンセル | 決定）
    if "再挑戦チケットを消費して" in joined or ("残り再挑戦回数" in joined and "決定" in joined):
        uses_jewel = any(word in joined for word in ("ジュエル", "有償", "購入", "課金"))
        return PageHit(
            "TOPS_RETRY_TICKET_CONFIRM",
            "ocr",
            fields={
                "uses_jewel": uses_jewel,
                "has_free_retry": (not uses_jewel) and "再挑戦チケット" in joined,
                "cancel": _find_btn(texts, "キャンセル", min_y=1080),
                "confirm": _find_btn(texts, "決定", min_y=1080),
            },
        )

    # ---- 再挑戦確認弹窗（試験或レッスン失败点次へ后弹出的一级确认框：TOPS終了 | 再挑戦）
    if "再挑戦確認" in joined or ("再挑戦が可能ですが" in joined and "TOPS終了" in joined):
        uses_jewel = any(word in joined for word in ("ジュエル", "有償", "購入", "課金"))
        return PageHit(
            "TOPS_RETRY_CONFIRM",
            "ocr",
            fields={
                "uses_jewel": uses_jewel,
                "has_free_retry": (not uses_jewel) and ("あと1回" in joined or "あと2回" in joined),
                "end_pos": _find_btn(texts, "TOPS終了", min_y=1080),
                "retry_pos": _find_btn(texts, "再挑戦", min_y=1080),
            },
        )

    # ---- 無料多卡定制「選択せずスキップ確認」弹窗（対象選択画面に戻る | 選択せず次へ，严禁与换卡スキップ混淆提前+1节号！）
    if (
        "対象選択画面" in joined
        or "選択せず次へ" in joined
        or ("選択せずスキップ" in joined and "カスタマイズ" in joined)
    ):
        return PageHit(
            "TOPS_FREE_CUSTOMIZE_SKIP_CONFIRM",
            "ocr",
            fields={
                "back_to_select": _find_btn(texts, "対象選択画面", min_y=1050)
                or _find_btn(texts, "に戻る", min_y=1050)
                or (210, 1160),
                "skip_next": _find_btn(texts, "選択せず次へ", min_y=1050) or (523, 1158),
            },
        )

    # ---- スキルカード入れ替え「スキップ確認」弹窗（キャンセル | 決定）
    if "スキップ確認" in joined or ("スキップしますか" in joined and "決定" in joined):
        return PageHit(
            "TOPS_CARD_SWAP_SKIP_CONFIRM",
            "ocr",
            fields={
                "dont_show": _find_btn(texts, "次回以降表示しない", min_y=880),
                "confirm": _find_btn(texts, "決定", min_y=1080) or (523, 1158),
                "cancel": _find_btn(texts, "キャンセル", min_y=1080) or (210, 1160),
            },
        )

    # ---- スキルカード入れ替え確認弹窗（注意：当前 Run 5 断点就在这一页！）
    if "スキルカード入れ替え確認" in joined or ("入れ替えますか" in joined and "決定" in joined):
        return PageHit("TOPS_CARD_SWAP_CONFIRM", "ocr", fields=read_card_swap_confirm(img, texts))

    # ---- スキルカード入れ替え主页（含重复卡提示时绝不能落入 commu！）
    if ("スキルカード入れ替え" in joined or ("所持スキルカード" in joined and "サブスキルカード" in joined)) and (
        "入れ替える" in joined or "スキップ" in joined
    ):
        return PageHit(
            "TOPS_CARD_SWAP",
            "ocr",
            fields={
                **hdr,
                "swap_btn": _find_btn(texts, "入れ替える", min_y=1020) or (379, 1092),
                "skip_btn": _find_btn(texts, "スキップ", min_y=1020) or (620, 1090),
                "duplicate_error": "重複しているカード" in joined,
            },
        )

    # ---- セットアップ内：体力回復確認弹窗
    if "体力回復確認" in joined:
        target_hp = target_max = None
        for t in texts:
            if 800 <= t.rect.center.y <= 910 and (m := re.search(r"^(\d+)/(\d+)$", _clean(t.text))):
                target_hp, target_max = int(m.group(1)), int(m.group(2))
        return PageHit(
            "TOPS_SETUP_HEAL_CONFIRM",
            "ocr",
            fields={
                **hdr,
                "target_hp": target_hp,
                "target_max": target_max,
                "plus_btn": (583, 944),
                "minus_btn": (136, 945),
                "confirm": _find_btn(texts, "回復する", min_y=1080) or (521, 1158),
                "cancel": _find_btn(texts, "キャンセル", min_y=1080) or (210, 1159),
            },
        )

    # ---- セットアップ内：カスタマイズ実行確認弹窗
    if "カスタマイズ実行確認" in joined or ("Pポイントを消費して以下のカスタマイズを実行" in joined):
        return PageHit(
            "TOPS_SETUP_CUSTOMIZE_CONFIRM",
            "ocr",
            fields={
                "confirm": _find_btn(texts, "実行する", min_y=1000) or (520, 1158),
                "cancel": _find_btn(texts, "キャンセル", min_y=1000) or (210, 1158),
            },
        )

    # ---- セットアップ内：单卡カスタマイズメニュー页
    if "カスタマイズメニュー" in joined and ("一覧に戻る" in joined or "実行する" in joined):
        card_text = " ".join(
            t.text.strip()
            for t in sorted(texts, key=lambda x: (x.rect.center.y, x.rect.x1))
            if 150 <= t.rect.center.y <= 460
        )
        preview = " ".join(
            t.text.strip()
            for t in sorted(texts, key=lambda x: (x.rect.center.y, x.rect.x1))
            if 560 <= t.rect.center.y <= 750
        )
        menu_text = " ".join(
            t.text.strip()
            for t in sorted(texts, key=lambda x: (x.rect.center.y, x.rect.x1))
            if 850 <= t.rect.center.y <= 1020
        )
        return PageHit(
            "TOPS_SETUP_CUSTOMIZE_MENU",
            "ocr",
            fields={
                "card_text": card_text,
                "preview": preview,
                "menu_text": menu_text,
                "cols": CUSTOM_MENU_COLS,
                "back": _find_btn(texts, "一覧に戻る", min_y=1080) or (237, 1159),
                "execute": _find_btn(texts, "実行する", min_y=1080) or (521, 1158),
                "exit": _find_btn(texts, "終了", min_y=980) or (643, 1050),
            },
        )

    # ---- 突破ボーナス触发的免费多卡定制页（顶部「カスタマイズ」+ 底部「キャンセル」+「カスタマイズ」，注意小字 0/2 常被整屏 OCR 漏读，绝不能落入 SKILL_CARD_ENHANCE！）
    prog_m = next(
        (
            (int(m.group(1)), int(m.group(2)))
            for t in texts
            if t.rect.center.y >= 1120 and (m := re.fullmatch(r"(\d+)/(\d+)", _clean(t.text)))
        ),
        None,
    )
    has_free_cust_top = any(_clean(t.text) == "カスタマイズ" and t.rect.center.y < 100 for t in texts)
    has_free_cust_btns = (
        any("キャンセル" in _clean(t.text) and t.rect.center.y >= 1080 for t in texts)
        and any(_clean(t.text) == "カスタマイズ" and t.rect.center.y >= 1080 for t in texts)
        and "もどる" not in joined
        and "終了" not in joined
        and "実行する" not in joined
    )
    if (prog_m is not None and any("カスタマイズ" in _clean(t.text) and t.rect.center.y < 100 for t in texts)) or (
        has_free_cust_top and has_free_cust_btns
    ):
        if prog_m is None:
            sub_crop = img[1170:1235, 420:625]
            if sub_crop.size:
                up_crop = cv2.resize(sub_crop, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
                for st in screen_texts(up_crop):
                    if m := re.search(r"(\d+)/(\d+)", _clean(st.text)):
                        prog_m = (int(m.group(1)), int(m.group(2)))
                        break
        return PageHit(
            "TOPS_FREE_CUSTOMIZE",
            "ocr",
            fields={
                "picked": prog_m[0] if prog_m else 0,
                "quota": prog_m[1] if prog_m else None,
                "confirm": _find_btn(texts, "カスタマイズ", min_y=1080) or (522, 1159),
                "cancel": _find_btn(texts, "キャンセル", min_y=1080) or (238, 1159),
            },
        )

    # ---- セットアップ内：50P 強化选卡网格页（顶部「スキルカード強化」或选中卡预览后底部仍有「強化可能スキルカードあとN枚」+「もどる」+「強化」）
    has_enhance_top = any("スキルカード強化" in _clean(t.text) and t.rect.center.y < 110 for t in texts)
    has_enhance_bottom = (
        "強化可能スキルカード" in joined
        or "強化するスキルカード" in joined
        or (
            "もどる" in joined
            and any(_clean(t.text) in ("強化", "強化する") and t.rect.center.y >= 1080 for t in texts)
        )
    )
    if (
        (has_enhance_top or has_enhance_bottom)
        and "カスタマイズ" not in joined
        and "強化確認" not in joined
        and ("もどる" in joined or ("終了" in joined and "強化" in joined))
    ):
        rem_e = re.search(r"あと(\d+)枚", joined)
        no_p_e = sum(1 for t in texts if "Pポイント不足" in _clean(t.text))
        return PageHit(
            "TOPS_SETUP_ENHANCE",
            "ocr",
            fields={
                **hdr,
                "remaining_cards": int(rem_e.group(1)) if rem_e else None,
                "no_p_count": no_p_e,
                "confirm": _find_btn(texts, "強化", min_y=1080) or (520, 1158),
                "back": _find_btn(texts, "もどる", min_y=1080) or (240, 1158),
                "exit": _find_btn(texts, "終了", min_y=1000) or (643, 1082),
            },
        )

    # ---- セットアップ内：カスタム选卡网格页（注意：选中某张卡后顶部标题 y<100 会被卡面详情遮挡，底部仍有「カスタマイズ可能スキルカードあとN枚」+「もどる」）
    has_custom_top = any("カスタマイズ" in _clean(t.text) and t.rect.center.y < 100 for t in texts)
    has_custom_bottom = "カスタマイズ可能スキルカード" in joined or (
        "もどる" in joined and any(_clean(t.text) == "カスタマイズ" and t.rect.center.y >= 1080 for t in texts)
    )
    if (has_custom_top or has_custom_bottom) and (
        "もどる" in joined or ("終了" in joined and "カスタマイズ" in joined)
    ):
        rem_m = re.search(r"あと(\d+)枚", joined)
        no_p_count = sum(1 for t in texts if "Pポイント不足" in _clean(t.text))
        return PageHit(
            "TOPS_SETUP_CUSTOMIZE",
            "ocr",
            fields={
                **hdr,
                "remaining_cards": int(rem_m.group(1)) if rem_m else None,
                "no_p_count": no_p_count,
                "confirm": _find_btn(texts, "カスタマイズ", min_y=1080) or (520, 1158),
                "back": _find_btn(texts, "もどる", min_y=1080) or (240, 1158),
                "exit": _find_btn(texts, "終了", min_y=1000) or (643, 1082),
            },
        )

    # ---- セットアップ内：买饮料/买卡/换卡/删卡/强化确认框（强化「スキルカードを強化しますか?」；删卡「スキルカードを削除しますか?」；换卡「チェンジしますか?」；购买「交換しますか?」）
    if (
        "スキルカードを強化しますか" in joined
        or "スキルカードを削除しますか" in joined
        or "チェンジしますか" in joined
        or "交換しますか" in joined
        or (
            # Run30 S5：货架卡片的强化预览与底部换卡按钮同时可见，不能拼成确认框。
            _find_btn(texts, "キャンセル", min_y=1000)
            and ("交換確認" in joined or "削除確認" in joined or "強化確認" in joined or "チェンジ確認" in joined)
            and (
                "交換する" in joined
                or "交換" in joined
                or "削除する" in joined
                or "強化する" in joined
                or "チェンジする" in joined
                or "チェンジ" in joined
                or "決定" in joined
            )
        )
    ):
        btn = (
            _find_btn(texts, "交換する", min_y=1000)
            or _find_btn(texts, "削除する", min_y=1000)
            or _find_btn(texts, "強化する", min_y=1000)
            or _find_btn(texts, "チェンジする", min_y=1000)
            or _find_btn(texts, "決定", min_y=1000)
            or _find_btn(texts, "交換", min_y=1080)
            or _find_btn(texts, "強化", min_y=1080)
            or _find_btn(texts, "削除", min_y=1080)
            or _find_btn(texts, "チェンジ", min_y=1080)
            or (523, 1159)
        )
        return PageHit(
            "TOPS_SETUP_ACTION_CONFIRM",
            "ocr",
            fields={
                "confirm": btn,
                "cancel": _find_btn(texts, "キャンセル", min_y=1000) or (211, 1159),
                "is_enhance": "スキルカードを強化しますか" in joined,
                "is_delete": "スキルカードを削除しますか" in joined,
                "is_change": "チェンジしますか" in joined or "チェンジ確認" in joined,
            },
        )

    # ---- セットアップ主页（含増加/回復浮窗展开态，或货架某格选中使中间按钮变为「チェンジ」/遮挡顶部提示）
    if "セットアップ" in joined and (
        "Pポイントと交換" in joined or "交換する" in joined or ("リフレッシュ" in joined and "カスタム" in joined)
    ):
        heal_popup = any(_clean(t.text) == "+5" and 690 <= t.rect.center.y <= 780 for t in texts) and any(
            "回復" in _clean(t.text) and 700 <= t.rect.center.y <= 800 for t in texts
        )
        bottom_ready = heal_popup or any(
            any(k in _clean(t.text) for k in ("終了", "カスタム", "リフレッシュ", "交換する", "チェンジ", "あと"))
            and t.rect.center.y >= 920
            for t in texts
        )
        if not bottom_ready:
            return PageHit("LOADING", "ocr")
        custom_left: int | None = None
        delete_left: int | None = None
        enhance_left: int | None = None
        for t in texts:
            if 970 <= t.rect.center.y <= 1040 and (m := re.search(r"あと(\d+)枚", _clean(t.text))):
                cx = t.rect.center.x
                n = int(m.group(1))
                if cx < 190:
                    enhance_left = n
                elif cx < 360:
                    delete_left = n
                else:
                    custom_left = n
        card_prices: list[tuple[int, tuple[int, int]]] = []
        for pos in SETUP_CARD_SLOTS:
            p_txt = next(
                (
                    int(_clean(t.text))
                    for t in texts
                    if 630 <= t.rect.center.y <= 680
                    and abs(t.rect.center.x - pos[0]) <= 45
                    and re.fullmatch(r"\d+", _clean(t.text))
                ),
                None,
            )
            if p_txt is not None:
                card_prices.append((p_txt, pos))
        drink_prices: list[tuple[int, tuple[int, int]]] = []
        for pos in SETUP_DRINK_SLOTS:
            p_txt = next(
                (
                    int(_clean(t.text))
                    for t in texts
                    if 820 <= t.rect.center.y <= 875
                    and abs(t.rect.center.x - pos[0]) <= 45
                    and re.fullmatch(r"\d+", _clean(t.text))
                ),
                None,
            )
            if p_txt is not None:
                drink_prices.append((p_txt, pos))
        return PageHit(
            "TOPS_SETUP",
            "ocr",
            fields={
                **hdr,
                "heal_popup": heal_popup,
                "enhance_left": enhance_left,
                "enhance_price": _enhance_price(texts),
                "delete_left": delete_left,
                "custom_left": custom_left,
                "drink_prices": drink_prices,
                "card_prices": card_prices,
                "exit_btn": _find_btn(texts, "終了", min_y=1020),
                "exchange_btn": _find_btn(texts, "交換する", min_y=1020) or SETUP_EXCHANGE_BTN,
            },
        )

    # ---- 突破ボーナス三选一（必须在 classify 之前，否则会被误判成 SELECT_DRINK！）
    if "受け取る突破ボーナス" in joined or ("突破ボーナス" in joined and "受け取る" in joined):
        return PageHit(
            "TOPS_BREAKTHROUGH",
            "ocr",
            fields={
                **hdr,
                "slots": BREAKTHROUGH_SLOTS,
                "rerolls": BREAKTHROUGH_REROLLS,
                "accept": _find_btn(texts, "受け取る", min_y=1030) or BREAKTHROUGH_ACCEPT,
            },
        )

    # ---- 報酬受取三选一（开局あさり & レッスン報酬，必须在 classify 之前！）
    if "報酬受取" in joined and ("受け取る" in joined or "受け取る報酬" in joined):
        return PageHit(
            "TOPS_REWARD",
            "ocr",
            fields={
                **hdr,
                "is_opening": "TOPS開始" in joined,
                "slots": REWARD_SLOTS,
                "rerolls": REWARD_REROLLS,
                "accept": _find_btn(texts, "受け取る", min_y=1030) or REWARD_ACCEPT,
            },
        )

    # ---- レッスン属性选择页
    if any(_clean(t.text) == "レッスン" and t.rect.center.y < 150 for t in texts) and (
        "PERFECTで" in joined or sum(1 for t in texts if "%" in t.text and 580 <= t.rect.center.y <= 680) >= 2
    ):
        pcts: list[tuple[int, float]] = []
        for t in texts:
            if 580 <= t.rect.center.y <= 680 and (m := re.search(r"(\d+(?:\.\d+)?)%", _clean(t.text))):
                pcts.append((int(t.rect.center.x), float(m.group(1))))
        pcts.sort(key=lambda x: x[0])
        bonus_pct = [v for _, v in pcts[:3]] if len(pcts) >= 3 else None
        select_btn = next(
            (
                (int(t.rect.center.x), int(t.rect.center.y))
                for t in texts
                if "SELECT" in _clean(t.text).upper() and t.rect.center.y >= 1080
            ),
            None,
        )
        return PageHit(
            "TOPS_LESSON_SELECT",
            "ocr",
            fields={
                **hdr,
                "bonus_pct": bonus_pct,
                "vo_pos": LESSON_VO_POS,
                "da_pos": LESSON_DA_POS,
                "vi_pos": LESSON_VI_POS,
                **{
                    key: select_btn if select_btn and abs(select_btn[0] - pos[0]) < 80 else None
                    for key, pos in (
                        ("vo_select_btn", LESSON_VO_POS),
                        ("da_select_btn", LESSON_DA_POS),
                        ("vi_select_btn", LESSON_VI_POS),
                    )
                },
            },
        )

    # ---- レッスン结算页 vs レッスン局内
    if any("残りターン数" in _clean(t.text) and t.rect.center.y < 90 for t in texts):
        next_btn = _find_btn(texts, "次へ", min_y=1070)
        if next_btn is not None:
            retry_btn = _find_btn(texts, "再挑戦", min_y=1070)
            retry_left = 1 if ("あと1回" in joined and retry_btn is not None) else 0
            perfect = any(_clean(t.text) == "PERFECT" and 450 <= t.rect.center.y <= 760 for t in texts)
            failed_banner = any("TOPS終了" in _clean(t.text) and 200 <= t.rect.center.y <= 760 for t in texts)
            cleared = perfect or (
                not failed_banner
                and (
                    any("CLEAR" in _clean(t.text) and 450 <= t.rect.center.y <= 760 for t in texts)
                    or "TOPS終了" not in joined
                )
            )
            return PageHit(
                "TOPS_LESSON_RESULT",
                "ocr",
                fields={
                    "perfect": perfect,
                    "cleared": cleared,
                    "retry_left": retry_left,
                    "retry_pos": retry_btn,
                    "next_pos": next_btn,
                },
            )
        if "TOPS終了" in joined or "再挑戦" in joined:
            # 结算动画淡入帧（底部「次へ」/「あと1回 再挑戦」尚未淡入），返回 LOADING 等 0.3s 完整渲染后再判结果！
            return PageHit("LOADING", "ocr")
        lh = read_lesson_hud(img, texts)
        has_lesson_hud = (
            lh.get("clear_remain") is not None
            or lh.get("perfect_remain") is not None
            or bool(lh.get("perfect_done"))
            or any(any(k in _clean(t.text) for k in ("CLEAR", "PERFECT")) and t.rect.center.y < 280 for t in texts)
        )
        if has_lesson_hud:
            return PageHit("TOPS_LESSON", "ocr", fields=lh)
        if (rk := read_tops_ranking(img)) is not None:
            return PageHit("TOPS_EXAM", "ocr+ranking", fields=rk)
        return PageHit("TOPS_LESSON", "ocr", fields=lh)

    # ---- 試験开场合格条件页
    if "合格条件" in joined and ("タップして次へ" in joined or "ライバルより高いスコア" in joined):
        return PageHit("TOPS_EXAM_BRIEFING", "ocr", fields={"tap": (360, 900)})

    # ---- 試験結果页（合格「突破」或不合格「TOPS終了」）
    has_pass = any(_clean(t.text) == "突破" and t.rect.center.y < 270 for t in texts)
    has_fail = any(_clean(t.text) == "TOPS終了" and t.rect.center.y < 270 for t in texts)
    if (has_pass or has_fail) and ("1st" in joined or "2nd" in joined):
        next_exam_btn = _find_btn(texts, "次へ", min_y=1050)
        if next_exam_btn is None:
            return PageHit("LOADING", "ocr")
        pts: list[tuple[int, int]] = []
        for t in texts:
            if "Pt" in t.text and 280 <= t.rect.center.y <= 560 and (val := _parse_int(t.text)) is not None:
                pts.append((int(t.rect.center.y), val))
        pts.sort()
        first_score = pts[0][1] if len(pts) >= 1 else None
        second_score = pts[1][1] if len(pts) >= 2 else None
        my_score = first_score if has_pass else second_score
        rival_score = second_score if has_pass else first_score
        retry_btn = _find_btn(texts, "再挑戦", min_y=1050)
        retry_left = 1 if ("あと1回" in joined and retry_btn is not None) else 0
        return PageHit(
            "TOPS_EXAM_RESULT",
            "ocr",
            fields={
                "passed": bool(has_pass),
                "my_score": my_score,
                "rival_score": rival_score,
                "retry_left": retry_left,
                "retry_pos": retry_btn or (128, 1132),
                "next_pos": next_exam_btn,
            },
        )

    # ---- 最终等级结算页（「合計TOPSスコア」+ 1~10 級）
    if "合計TOPSスコア" in joined:
        total_score = None
        grade = read_final_grade(img)
        for t in sorted(texts, key=lambda x: x.rect.center.y):
            cy = t.rect.center.y
            if cy >= 820 and "Pt" in t.text and (val := _parse_int(t.text)) is not None:
                total_score = val
        return PageHit(
            "TOPS_FINAL_RESULT",
            "ocr",
            fields={
                "grade": grade,
                "total_score": total_score,
                "next_pos": _find_btn(texts, "次へ", min_y=1050) or (360, 1160),
            },
        )

    # ---- 开局编成 3 步页（1.アイドル選択 → 2.サブメモリー選択 → 3.開始確認）
    if "1.アイドル選択" in joined or ("アイドル選択" in joined and "次へ" in joined):
        return PageHit(
            "TOPS_PREP_1",
            "ocr",
            fields={
                "empty_main": "メインメモリー編成" in joined and joined.count("-%") >= 2,
                "idol_id": _selected_idol(texts),
                "next_pos": _find_btn(texts, "次へ", min_y=1000),
            },
        )
    if "サブメモリー選択" in joined or "サプメモリー選択" in joined:
        form_no = None
        for t in texts:
            if m := re.search(r"メモリー編成(\d+)", _clean(t.text)):
                form_no = int(m.group(1))
        return PageHit(
            "TOPS_PREP_2",
            "ocr",
            fields={
                "formation_no": form_no,
                "idol_id": _selected_idol(texts),
                "next_pos": _find_btn(texts, "次へ", min_y=1000),
            },
        )
    if "3.開始確認" in joined or ("開始確認" in joined and "挑戦する" in joined):
        pcts_p3: list[tuple[int, float]] = []
        max_hp_p3 = None
        for t in texts:
            s = _clean(t.text)
            cy, cx = t.rect.center.y, t.rect.center.x
            if 220 <= cy <= 300 and (m := re.search(r"(\d+(?:\.\d+)?)%", s)):
                pcts_p3.append((int(cx), float(m.group(1))))
            if 165 <= cy <= 225 and cx >= 600 and re.fullmatch(r"\d{2,3}", s):
                max_hp_p3 = int(s)
        pcts_p3.sort(key=lambda x: x[0])
        return PageHit(
            "TOPS_PREP_3",
            "ocr",
            fields={
                "idol_id": _selected_idol(texts),
                "bonus_pct": [v for _, v in pcts_p3[:3]] if len(pcts_p3) >= 3 else None,
                "max_hp": max_hp_p3,
                "start_pos": _find_btn(texts, "挑戦する", min_y=1000),
            },
        )

    # 首次进入的剧情也带等級試験标题。核对底部剧情工具栏后逐句翻页。
    if (
        "初星プロデューサー等級試験" in joined
        and _find_btn(texts, "SKIP", min_y=1160, max_y=1240)
        and _find_btn(texts, "ログ", min_y=1160, max_y=1240)
        and _find_btn(texts, "AUTO", min_y=1160, max_y=1240)
    ):
        return PageHit("TOPS_SPLASH", "ocr", fields={"tap": (640, 1095)})

    # ---- TOPS 首页
    if "初星プロデューサー等級試験" in joined or (
        "マイベスト等級" in joined and any(label in joined for label in BUTTONS.values())
    ):
        routes = {
            name: pos for name, label in BUTTONS.items() if (pos := _find_btn(texts, label, min_y=650, max_y=950))
        }
        return PageHit("TOPS_TOP", "ocr", fields={"routes": routes})

    # ---- コンテスト选择页（含 TOPS 入口卡片）
    if any("TOPS" in _clean(t.text) and 620 <= t.rect.center.y <= 780 for t in texts) and (
        "コンテスト" in joined or "への道" in joined or "ヘの道" in joined
    ):
        tops_btn = _find_btn(texts, "TOPS", min_y=620, max_y=780) or (467, 703)
        return PageHit("TOPS_CONTEST", "ocr", fields={"tops_pos": tops_btn})

    # ---- TOPS 课后/考后过场展示页（スコアボーナス上昇 / 残りターンボーナス / MISSION 结算 / 突破ボーナス开场横幅 / 删卡・强化・定制・获取结果提示 / 标题页 TAP TO START）
    if (
        "MISSION" in joined
        or "スコアボーナスが" in joined
        or "上昇した" in joined
        or "残りターンボーナス" in joined
        or ("突破ボーナス" in joined and "受け取る" not in joined)
        or "削除しました" in joined
        or "強化しました" in joined
        or "カスタマイズしました" in joined
        or "獲得しました" in joined
        or "入手しました" in joined
        or "回復しました" in joined
        or "変更しました" in joined
        or "TAPTOSTART" in joined.upper()
    ):
        return PageHit("TOPS_SPLASH", "ocr", fields={"tap": (360, 1050)})

    # ---- 主页兜底（活动横幅遮挡模板时用 OCR 识别：底部プロデュース + 顶部体力 /100）
    if "プロデュース" in joined and "/100" in joined and "コンテスト" not in joined:
        return PageHit("home", "ocr", fields={})

    # 4. 其余通用页（SKILL_CARD_REMOVAL / ENHANCE / PDRINK_MAX / ACQUIRE / LOADING / home / DIALOG 等）
    if any(any(k in _clean(t.text) for k in ("CLEAR", "PERFECT")) and t.rect.center.y < 280 for t in texts):
        return PageHit("TOPS_LESSON", "ocr", fields=read_lesson_hud(img, texts))
    hit = classify(img)
    if hit.name in ("TOWER_EXAM", "EXAM") and (rk := read_tops_ranking(img)) is not None:
        return PageHit("TOPS_EXAM", hit.source, fields=rk)
    if hit.name == "PRACTICE":
        return PageHit("TOPS_LESSON", hit.source, fields=read_lesson_hud(img, texts))
    return hit
