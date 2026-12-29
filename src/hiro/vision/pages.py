# 部分逻辑基于 KAA（kotones-auto-assistant，GPL-3.0）的识别接口、主数据与界面模板
"""H.I.F 培育里 KAA 认不出的页面（页面地图 docs/pages-hif.md）。

只在 KAA 给 None / IDLE 时调用（hiro.vision.scene），所以不影响已有页面的速度。顺序：
1. 弹窗（DIALOG）：橙黄渐变标题条（numpy 找行带，约 3 ms）+ 标题 OCR → kind。
2. 其余页面：整帧 OCR 一次（约 0.3–0.8 s，只发生在认不出的帧上），按文字锚点判定。
页面名与字段见 docs/pages-hif.md；过渡帧（倒计时、考试标题卡、课程结果动画等）统一给 TRANSITION（kind 区分），应当按转场处理。
"""

import re
import unicodedata
from functools import cache

from hiro.vision.textnorm import contains  # OCR 容错匹配（用户 11-21）

import cv2
import numpy as np
from cv2.typing import MatLike

# ---------------------------------------------------------------- 弹窗
HEADER_X = (30, 690)
HEADER_MIN_FRAC = 0.55  # 行内橙黄像素占比（标题条 0.67–0.76，其余画面没有连续 25 行以上达到）
HEADER_H = (25, 70)
HEADER_KEEP_FRAC = 0.45  # 标题条开始要 ≥ HEADER_MIN_FRAC，之后 ≥ 这个值就算同一条（滞回）：
# 「プロデュース再開」标题条右侧有白色「リタイア」按钮，几行橙色只占 0.54，原来标题条被切断、整个框认不出（第二十局 r1 #207）
HEADER_LONG_TITLE_FRAC = 0.3  # 第二级滞回：长标题白字压低了中间几行的橙色占比
TITLE_WHITE_MIN = 0.03  # 标题条左段白字像素占比：弹窗 0.046–0.126；获得演出名称栏、橙色背景 ≤ 0.009
# 标题关键字 → kind（按顺序匹配；OCR 偶有错字，用关键字而不是全文）
DIALOG_KINDS = (
    ("ターン終了", "turn_end"),  # 考试：还有可打的牌时跳过回合
    ("使用確認", "drink_use_confirm"),  # 考试：Pドリンク使用確認（效果对象不存在）
    ("ドリンク詳細", "drink_detail"),  # 考试：点饮料后的详情（使う / 捨てる）
    ("相談終了", "consult_end"),
    (
        "インターバル終了",
        "interval_end",
    ),  # 本战轮间还剩 P 时点「終了」：「インターバル終了確認」→「本戦へ」(500,1160)（mainz4 11-18）
    ("カスタマイズ確認", "customize_confirm"),
    ("カスタマイズを実行", "customize_confirm"),
    ("特別指導終了", "guidance_end"),  # 还有可定制次数时点「終了」：「特別指導終了確認」→「終了する」(500,1160)
    (
        "カスタマイズ",
        "customize_confirm",
    ),  # 特別指導「カスタマイズ実行確認」（OCR 常把「実」读成「美」）→「実行する」(500,1160)
    ("交換確認", "exchange"),  # 相談购买确认（hiro.vision.deck.read_confirm_dialog）
    ("削除", "delete"),  # スキルカード削除确认
    ("リタイア", "retire"),  # プロデュース・リタイア確認：绝不能点确认
    ("破棄", "data_discard"),  # プロデュースデータの破棄（开局时其他端末有进行中的培育）：绝不能点确认
    ("所持上限", "pdrink_max"),
    ("報酬スキップ", "reward_skip"),
    ("リフレッシュ", "refresh_confirm"),
    (
        "通信エラー",
        "comm_error",
    ),  # 「通信エラー」：confirm = read_comm_error（リトライ可选 / 时间太久只能閉じる回标题）
    ("通信工ラー", "comm_error"),  # OCR 常把「エ」读成「工」
    ("再抽選確認", "reroll_confirm"),  # 「スキルカード再抽選確認」：处理见 interrupts.reroll_confirm（按标题字样认）
    (
        "再挑戦",
        "retry_confirm",
    ),  # 本战敗退后「再挑戦確認」：confirm = read_retry_confirm（免费 / 券 / ジュエル），决定 / キャンセル
    (
        "再開",
        "produce_resume",
    ),  # 首页「プロデュース再開」：标题条右侧有「リタイア」按钮，不算危险框（点「再開する」）  # 轮间 / 相談刷新货架「リフレッシュ確認」（P 10 → 更新する；confirm 见 read_refresh_confirm）
)

DANGER_KINDS = {"retire", "data_discard"}
CONFIRM_DIALOG_KINDS = {"exchange", "delete"}  # 这两种弹窗另读 confirm（hiro.vision.deck.read_confirm_dialog）
REFRESH_CANCEL, REFRESH_OK = (
    (215, 1160),
    (505, 1160),
)  # 「リフレッシュ確認」按钮（第十八局本战轮间实测）；OCR 读到时用读到的位置
DANGER_WORDS = ("リタイア", "破棄")
ZH_DIALOG_KINDS = (
    ("通信错误", "comm_error"),
    ("网络错误", "comm_error"),
    ("网路错误", "comm_error"),
    ("再挑战确认", "retry_confirm"),
    ("再挑战", "retry_confirm"),
    ("刷新确认", "refresh_confirm"),
    ("列表更新", "refresh_confirm"),
    ("交换确认", "exchange"),
    ("删除", "delete"),
    # 「继续培育」弹窗标题栏右侧可能带「退场」按钮，须先于「退场」归类为 produce_resume；
    # read_dialog 仍会对 produce_resume 扫描所有非「退场」高危词（废弃/覆盖/其他设备/宝石/付费/返回标题等）。
    ("重新开始", "produce_resume"),
    ("继续培育", "produce_resume"),
    ("退场", "retire"),
    ("放弃培育", "retire"),
    ("废弃", "data_discard"),
    ("破弃", "data_discard"),
    ("其他设备", "other_device"),
    ("其他终端", "other_device"),
    ("别的设备", "other_device"),
    ("持有上限", "pdrink_max"),
    ("跳过报酬", "reward_skip"),
)
ZH_DIALOG_BODY_KINDS = (
    ("退场", "retire"),
    ("放弃", "retire"),
    ("废弃", "data_discard"),
    ("破弃", "data_discard"),
    ("其他设备", "other_device"),
    ("其他终端", "other_device"),
    ("别的设备", "other_device"),
    ("覆盖", "other_device"),
    ("删除", "delete"),
    ("交换", "exchange"),
    ("使用AP饮料", "ap_refill"),
    ("消耗AP饮料", "ap_refill"),
)
ZH_DANGER_KINDS = {"retire", "data_discard", "other_device"}
ZH_DANGER_WORDS = (
    "废弃",
    "退场",
    "放弃",
    "破弃",
    "在其他设备",
    "其他终端",
    "别的设备",
    "覆盖",
    "宝石",
    "购买",
    "充值",
    "付费",
    "有偿",
    "有償",
    "氪金",
)
ZH_PAID_WORDS = ("宝石", "寶石", "购买", "購買", "充值", "付费", "付費", "有偿", "有償", "氪金", "ジュエル")
DIALOG_BODY_KINDS = (
    ("リタイア", "retire"),
    ("破棄", "data_discard"),
    ("削除しますか", "delete"),
    ("交換しますか", "exchange"),
)


def _bands(frac: np.ndarray, keep: float) -> list[tuple[int, int]]:
    out, y = [], 0
    while y < len(frac):
        if frac[y] >= HEADER_MIN_FRAC:
            start = y
            while y < len(frac) and frac[y] >= keep:
                y += 1
            if HEADER_H[0] <= y - start <= HEADER_H[1]:
                out.append((start, y))
        y += 1
    return out


def _header_bands(img: MatLike) -> list[tuple[int, int]]:
    hsv = cv2.cvtColor(img[:, HEADER_X[0] : HEADER_X[1]], cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    frac = ((h >= 8) & (h <= 30) & (s >= 110) & (v >= 190)).mean(axis=1)
    out = _bands(frac, HEADER_MIN_FRAC)
    if not any(_title_white(img, y1, y2) for y1, y2 in out):
        # 一条带白字标题的都没有时才放宽（滞回）：开始仍要 ≥ HEADER_MIN_FRAC，之后 ≥ HEADER_KEEP_FRAC 就算同一条。
        # 原算法认得出的框结果不变（全帧放宽会把标题条和下方橙色区域连成一片、超高被丢，61 帧回退）
        out = [
            (y1, y2) for y1, y2 in _bands(frac, HEADER_KEEP_FRAC) if _white_body(img, y2)
        ]  # 放宽后还要求下方是白色框体（砖墙背景的误检没有）
    if not any(_title_white(img, y1, y2) for y1, y2 in out):
        # 再放宽一级：标题很长、白字占满整条（N.I.A「NEXT IDOL AUDITIONライブ設定」11-17：中间几行橙色只占 0.36–0.53，
        # 标题条被切成几段、每段都不够 HEADER_H，整个框认不出，中断层看不到）。同样要求下方是白色框体
        out = [(y1, y2) for y1, y2 in _bands(frac, HEADER_LONG_TITLE_FRAC) if _white_body(img, y2)]
    if not any(_title_white(img, y1, y2) for y1, y2 in out):
        out = _header_on_orange(img, frac)
    return out


ORANGE_BG_MIN = 0.8  # 标题条上方 60 行橙黄占比的平均：加载画面 1.0，获得演出名称栏上方是场景
HEADER_ON_ORANGE_H = 65  # 整片橙黄背景上的弹窗：从白色框体上沿往上取这么高当标题条（实测标题条 870–936）


def _header_on_orange(img: MatLike, frac: np.ndarray) -> list[tuple[int, int]]:
    """资源下载的加载画面整片橙黄，弹窗标题条和背景连成一片、超高被丢（11-19：E209 通信エラー 认不出，中断层没点リトライ，
    180 s 停机）。改从白色框体的上沿找：上一行还是橙黄、这一行起连续 40 行近白，往上取 HEADER_ON_ORANGE_H 行，要有白色标题字。"""
    hsv = cv2.cvtColor(img[:, HEADER_X[0] : HEADER_X[1]], cv2.COLOR_BGR2HSV)
    wh = ((hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 225)).mean(axis=1)
    out = []
    for y in range(HEADER_ON_ORANGE_H, len(frac) - 40):
        # 白框上沿和标题条之间有 1–2 行过渡色（实测 938 行橙白都不是）：上面 4 行里有橙黄行就算紧挨着
        if wh[y - 1] < 0.3 and float(frac[y - 4 : y].max()) >= HEADER_MIN_FRAC and bool((wh[y : y + 40] >= 0.6).all()):
            above = frac[max(0, y - HEADER_ON_ORANGE_H - 60) : y - HEADER_ON_ORANGE_H]
            if above.size == 0 or float(above.mean()) < ORANGE_BG_MIN:
                continue  # 标题条上方不是整片橙黄（获得演出的金色名称栏上面是场景）：不是这种情况
            if _title_white(img, y - HEADER_ON_ORANGE_H, y):
                out.append((y - HEADER_ON_ORANGE_H, y))
    return out


def _white_body(img: MatLike, y2: int) -> bool:
    """标题条正下方是确认框的白色正文：y2+10 起 50 行、x 60–660 里近白像素占比 ≥ 0.6。"""
    crop = img[y2 + 10 : min(img.shape[0], y2 + 60), 60:660]
    if crop.shape[0] < 10:
        return False  # 标题条贴着画面底边，下面没有框体
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    return float(((hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 225)).mean()) >= 0.6


TITLE_RETRY_H, TITLE_RETRY_UP = 40, 40  # 标题条高度不到这么多、标题读空时，往上多裁这么多重读


def _title_white(img: MatLike, y1: int, y2: int) -> bool:
    hsv = cv2.cvtColor(img[y1:y2, 40:320], cv2.COLOR_BGR2HSV)
    return ((hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 235)).mean() >= TITLE_WHITE_MIN


def dialog_header(img: MatLike) -> tuple[int, int] | None:
    """只用像素判断有没有弹窗（约 20ms，不做 OCR）：最下面一条带白色标题字的橙黄标题条 (y1, y2)，没有返回 None。
    与 read_dialog 同一判据；考试执行用它决定要不要 OCR 弹窗区。"""
    return next(((y1, y2) for y1, y2 in reversed(_header_bands(img)) if _title_white(img, y1, y2)), None)


def reward_skip_on_top(img: MatLike | None) -> bool:
    """「報酬スキップ」确认框在最上层：先看标题模板；模板没命中再按弹窗标题 OCR（read_dialog 的 kind）。
    11-29 DMM 客户区 540x960、截图放大到 720x1280 时标题模板常常对不上（同一局「Pドリンク所持上限」标题白字 0.53 / 阈值 0.8）。"""
    if img is None:
        return False
    from hiro.vision.ui_templates import tpl

    if tpl("InProduce.TextPDrinkMaxConfirmTitle").exists(img):
        return True
    if not isinstance(img, np.ndarray):
        return False  # 不是截图（测试替身）：只按模板判
    d = read_dialog(img)
    return d is not None and d.get("kind") == "reward_skip" and not d.get("danger")


def daily_login_calendar(img: MatLike) -> bool:
    """全屏登录日历（非弹窗）：双语页头、登录天数和剩余天数必须同时匹配。"""
    import re

    from hiro.loop.date_change import is_login_bonus
    from hiro.vision.ocr import screen_texts
    from hiro.vision.quick import has_purchase_words

    texts = screen_texts(img)
    header = [t.text.replace(" ", "") for t in texts if t.rect.center.y < 210]
    lines = [t.text.replace(" ", "") for t in texts]
    joined = "".join(lines)
    return (
        "LOGINBONUS" in header
        and any(is_login_bonus(t) for t in header)
        and bool(re.search(r"[0-9]+日ログインまで", joined))
        and bool(re.search(r"あと[0-9]+日", joined))
        and not has_purchase_words(lines)
        and not any(
            w in joined
            for w in (
                "消費",
                "有償",
                "課金",
                "ショップ",
                "交換",
                "確認",
                "決定",
                "キャンセル",
                "破棄",
                "リタイア",
                "別の端末",
                "他の端末",
                "通信エラー",
                "データ連携",
            )
        )
    )


def panel_mission_banner(img: MatLike) -> bool:
    """面板任务宣传图底部橙色奖励说明并非弹窗标题。"""
    from hiro.loop.date_change import banner_close_button
    from hiro.vision.ocr import ocr_boxes
    from hiro.vision.quick import has_purchase_words

    boxes = ocr_boxes(img)
    lines = [t.replace(" ", "") for t, _, _ in boxes]
    text = "".join(lines)
    return (
        "パネルミッション" in lines
        and "イベントへ" in lines
        and "パネル全クリアで" in text
        and "もらえる" in text
        and not has_purchase_words(lines)
        and not any(
            w in text
            for w in (
                "消費",
                "有償",
                "課金",
                "交換",
                "確認",
                "決定",
                "キャンセル",
                "破棄",
                "リタイア",
                "別の端末",
                "他の端末",
                "通信エラー",
                "データ連携",
            )
        )
        and banner_close_button(img, boxes) is not None
    )


def read_dialog(img: MatLike, *, locale: str | None = None) -> dict | None:
    """橙黄标题条的弹窗 → {kind, title, body, danger, y}（body：标题条下面的正文 OCR）。danger：リタイア / 培育数据破棄 这类绝不能确认的弹窗（标题或正文含关键字）。有多个（详情框上叠确认框）时取最下面那个（后弹出的在上层、位置靠下）。
    标题认不出关键字时 kind="other"、title 为 OCR 原文；没有标题条返回 None。"""
    from hiro.devices.dmm_locale import resolve_dmm_locale
    from hiro.vision.ocr import ocr

    eff_locale = resolve_dmm_locale(locale)

    for y1, y2 in reversed(_header_bands(img)):
        if not _title_white(img, y1, y2):
            continue  # 没有白色标题字：获得演出的金色名称栏、橙色背景的场景
        title = "".join(t for t, _ in ocr(img[max(0, y1 - 4) : y2 + 4, 20:560])).replace(" ", "")
        kind = next((k for key, k in DIALOG_KINDS if key in title), "other")
        if kind == "other" and y2 - y1 < TITLE_RETRY_H:
            # 标题条被大号白字切成两段时只认出下半截（「スキルカード再抽選確認」：条 635–695，认出 670–695；
            # 「インターバル終了確認」：753–786 / 787–816 两段，取的是下面那段），字被裁掉上半：往上多裁一截再读。
            # 原来只在读空时重读：Vision / RapidOCR 读半截字给空串，SIMD 会读出乱码（「1ノターパル終了確認」
            # 「Xキ力一个書描送唯読」），不重读就认不出框、实机卡住。现在没认出关键字就重读，重读认出了才换
            tall = "".join(t for t, _ in ocr(img[max(0, y1 - TITLE_RETRY_UP) : y2 + 4, 20:560])).replace(" ", "")
            tall_kind = next((k for key, k in DIALOG_KINDS if key in tall), "other")
            if tall_kind != "other" or not title:
                title, kind = tall, tall_kind
        if not title:
            continue
        # 正文总要读：标题 OCR 偶尔乱码（实测「プロデュース・リタイア確認」→「ーメリダイノ唯談」），
        # 危险弹窗不能只靠标题。danger=True 时执行侧一律只点キャンセル（不依赖 kind 判没判对）
        crop = img[y2 : min(img.shape[0], y2 + 450), 20:700]
        body = (
            "".join(t for t, _ in ocr(crop)).replace(" ", "") if crop.size else ""
        )  # 标题条贴着画面底边：没有正文可读
        if eff_locale == "zh-CN":
            from hiro.vision.localify_dict import normalize_display_text

            title_norm = normalize_display_text(title, field_scope="dialog")[0].replace(" ", "")
            body_norm = normalize_display_text(body, field_scope="dialog")[0].replace(" ", "")
            combined_norm = f"{title_norm}\n{body_norm}"
            if kind == "other":
                kind = next((k for key, k in ZH_DIALOG_KINDS if key in title_norm), "other")
            if kind == "other":
                kind = next((k for key, k in DIALOG_BODY_KINDS if key in body), "other")
            if kind == "other":
                kind = next((k for key, k in ZH_DIALOG_BODY_KINDS if key in body_norm or key in combined_norm), "other")
            unreadable = not body.strip()
            if kind == "produce_resume":
                resume_jp_danger = ("破棄",)
                resume_zh_raw_danger = (
                    "废弃",
                    "廢棄",
                    "廃弃",
                    "破弃",
                    "破棄",
                    "覆盖",
                    "覆蓋",
                    "其他设备",
                    "其他設備",
                    "其他终端",
                    "其他終端",
                    "别的设备",
                    "別的設備",
                    "宝石",
                    "寶石",
                    "付费",
                    "付費",
                    "购买",
                    "購買",
                    "充值",
                    "有偿",
                    "有償",
                    "氪金",
                    "返回标题",
                    "返回標題",
                    "回到标题",
                    "回到標題",
                )
                resume_zh_norm_danger = (
                    "废弃",
                    "放弃",
                    "破弃",
                    "覆盖",
                    "其他设备",
                    "在其他设备",
                    "其他终端",
                    "别的设备",
                    "宝石",
                    "付费",
                    "购买",
                    "充值",
                    "有偿",
                    "氪金",
                    "返回标题",
                    "回到标题",
                )
                combined_raw = f"{title}\n{body}"
                danger = (
                    unreadable
                    or kind in DANGER_KINDS
                    or kind in ZH_DANGER_KINDS
                    or any(contains(title, w) or contains(body, w) for w in resume_jp_danger)
                    or any(w in title or w in body or w in combined_raw for w in resume_zh_raw_danger)
                    or any(w in title_norm or w in body_norm or w in combined_norm for w in resume_zh_norm_danger)
                )
            else:
                danger = (
                    unreadable
                    or kind in DANGER_KINDS
                    or kind in ZH_DANGER_KINDS
                    or any(contains(title, w) or contains(body, w) for w in DANGER_WORDS)
                    or any(w in title_norm or w in body_norm or w in combined_norm for w in ZH_DANGER_WORDS)
                    or (kind != "comm_error" and any(w in combined_norm for w in ("返回标题", "回到标题")))
                )
            return {
                "kind": kind,
                "title": title,
                "body": body,
                "danger": danger,
                "y": int((y1 + y2) // 2),
                "unreadable": unreadable,
            }
        if kind == "other":
            kind = next((k for key, k in DIALOG_BODY_KINDS if key in body), "other")
        danger = kind in DANGER_KINDS or (
            kind != "produce_resume" and any(contains(title, w) or contains(body, w) for w in DANGER_WORDS)
        )
        # 日历的橙色页头也会匹配标题条。真正的弹窗和危险内容仍由原逻辑处理。
        if (
            kind == "other"
            and not danger
            and y2 < 220
            and ("インボーナ" in title or "LOGINBONUS" in title)
            and daily_login_calendar(img)
        ):
            continue
        if (
            kind == "other"
            and not danger
            and 800 < y1 < 940
            and title.startswith("パネル全クリアで")
            and panel_mission_banner(img)
        ):
            continue
        return {"kind": kind, "title": title, "body": body, "danger": danger, "y": int((y1 + y2) // 2)}
    return None


# ---------------------------------------------------------------- 整帧文字锚点
def _texts(img: MatLike) -> list[tuple[str, tuple[int, int, int, int]]]:
    from hiro.vision.ocr import ocr_boxes

    return [(t.replace(" ", ""), b) for t, _, b in ocr_boxes(img)]


def _has(boxes, word: str, y_range: tuple[int, int] = (0, 1280)) -> tuple | None:
    from hiro.vision.ocr import engine

    loose = len(word) >= 4 and engine() != "vision"  # RapidOCR 等常错一个字（「スター性獲得」→「ネター性獲得」）
    if loose:
        # 长音「ー」常读成「一」，再错一个字就超出容错（DMM qualifydmm1-00340「ス夕一性獲得」）：先统一长音再比
        word = word.translate(_DASHES)
        boxes = [(t.translate(_DASHES), b) for t, b in boxes]
    return next(
        (
            b
            for t, b in boxes
            if (word in t or (loose and _contains_near(t, word))) and y_range[0] <= (b[1] + b[3]) // 2 <= y_range[1]
        ),
        None,
    )


_DASHES = str.maketrans({"一": "ー", "－": "ー", "-": "ー", "―": "ー", "ｰ": "ー"})


def _contains_near(text: str, word: str) -> bool:
    """text 里有一段与 word 等长、只差一个字；≥6 字的 word 掉了任意一个字也算
    （RapidOCR「カスタマイズメニュ」丢了末尾长音，「ス一性獲得」丢了中间的「タ」）。"""
    n = len(word)
    if n >= 6 and any(word[:i] + word[i + 1 :] in text for i in range(n)):
        return True
    return any(sum(a != b for a, b in zip(text[i : i + n], word, strict=True)) <= 1 for i in range(len(text) - n + 1))


_last: tuple[tuple[str, bytes], tuple[str, dict] | None] | None = None


def classify_page(img: MatLike, *, locale: str | None = None) -> tuple[str, dict] | None:
    """KAA 认不出的帧 → (页面名, 识别字段) 或 None。同一帧（缩略图+语言相同）连续调用直接复用（scene 判页后 extract 再取字段）。"""
    global _last
    from hiro.devices.dmm_locale import resolve_dmm_locale

    eff_locale = resolve_dmm_locale(locale)
    cache_locale = eff_locale
    if eff_locale == "zh-CN":
        from hiro.vision.localify_dict import current_dictionary

        dictionary = current_dictionary(locale=eff_locale)
        if dictionary is not None and dictionary.epoch is not None:
            cache_locale += dictionary.epoch.fingerprint()
    key = (cache_locale, cv2.resize(img, (45, 80), interpolation=cv2.INTER_AREA).tobytes())
    if _last is not None and _last[0] == key:
        return _last[1]
    result = _classify_page(img, locale=eff_locale)
    _last = (key, result)
    return result


def acquire_over(img: MatLike) -> dict | None:
    """KAA 已判成某页（相談）但上面盖着获得演出时用：只读名称栏（约 80 ms），不做整帧 OCR。"""
    from hiro.vision.deck import read_acquire_popup

    return read_acquire_popup(img)


def page_fields(page: str, img: MatLike, *, locale: str | None = None) -> dict:
    """extract 用：本模块页面的识别字段（与 classify_page 判出的同一页面才有）。"""
    from hiro.devices.dmm_locale import resolve_dmm_locale

    eff_locale = resolve_dmm_locale(locale)
    if page == "ACQUIRE":
        acquired = acquire_over(img)
        if acquired is not None:
            return acquired
    hit = classify_page(img, locale=eff_locale)
    if hit is None or hit[0] != page:
        return {"error": f"画面不再是 {page}"}
    if page == "DIALOG" and hit[1].get("kind") in CONFIRM_DIALOG_KINDS:
        from hiro.vision.deck import read_confirm_dialog

        return {
            **hit[1],
            "confirm": read_confirm_dialog(img),
        }  # 交換確認 / 削除确认：买 / 删的是哪件、价格（事件 SHOP_BUY / CARD_DELETE）
    if page == "DIALOG" and hit[1].get("kind") == "comm_error":
        return {
            **hit[1],
            "confirm": read_comm_error(img, hit[1].get("y"), locale=eff_locale),
        }  # 通信エラー：按钮位置 / 能不能リトライ
    if page == "DIALOG" and hit[1].get("kind") == "retry_confirm":
        return {
            **hit[1],
            "confirm": read_retry_confirm(img, hit[1].get("y"), locale=eff_locale),
        }  # 再挑戦確認：免费 / 券 / ジュエル / 剩余次数
    if page == "DIALOG" and hit[1].get("kind") == "refresh_confirm":
        return {
            **hit[1],
            "confirm": read_refresh_confirm(img, hit[1].get("y"), locale=eff_locale),
        }  # 刷新确认：P 前后 / ジュエル / 按钮
    return hit[1]


# N348：不是弹窗、被 read_dialog 当成弹窗（kind=other）的演出帧。画面上有这些字（按钮 / 危险操作）就不认成演出，照旧当弹窗
# （宁可交 LLM，也不把真弹窗当演出点掉）。同 hiro.loop.advance.BLOCK_WORDS，再加几个弹窗按钮
LOOKALIKE_STOP = ("購入", "ジュエル", "破棄", "リタイア", "キャンセル", "決定", "使う", "受け取る", "はい", "いいえ", "閉じる",
                  "次へ", "終了", "交換", "強化", "削除", "チェンジ", "実行", "リトライ", "タイトルへ", "選択してください",
                  "開始確認", "開始する", "OK", "スキップ", "使用")  # fmt: skip
LOOKALIKE_BONUS_DY = 45  # 「パラメータボーナス」大字中心和「标题条」中线（read_dialog 的 y）最多差这么多（实测 20）
LOOKALIKE_CLEAR_MAX_Y = 320  # 「オーディションクリア」「試験クリア」标题在画面上方（实测 y≈228）
LOOKALIKE_CLEAR = re.compile(r"(オーディショ|[試式]験).{0,2}リア")
LOOKALIKE_TAG_MIN_Y = 700  # 被当成标题条的名牌在台词框上（实测 y≈929）


def _stop_norm(t: str) -> str:
    """比停止词前的归一化：NFKC（全角「ＯＫ」→「OK」）+ 大写（「ok」→「OK」）+ 去空格。"""
    return unicodedata.normalize("NFKC", t).upper().replace(" ", "")


_LOOKALIKE_STOP_NORM = tuple(_stop_norm(w) for w in LOOKALIKE_STOP)


def lookalike_blocked(texts) -> str | None:
    """画面上有 LOOKALIKE_STOP 的字（按钮 / 危险操作）就返回命中的词：判页（dialog_lookalike）和 play.advance 的复核共用。"""
    norm = [_stop_norm(t) for t in texts]
    return next((w for w, n in zip(LOOKALIKE_STOP, _LOOKALIKE_STOP_NORM) if any(n in t for t in norm)), None)


def dialog_lookalike(dialog: dict, boxes) -> str | None:
    """read_dialog 认出的「弹窗」其实是演出（N348，12-15 DMM c3c9：9 次 DIALOG 里 8 次是这样，每次空等 3–5 s 交 LLM，LLM 都回 tap_blank）：
    - param_bonus：自主レッスン 后的「パラメータボーナス」发光大字，橙色描边被当成标题条（大字就在那一行）；
    - exam_clear：选拔「オーディションクリア」/ 初 的中间・最终「試験クリア」（画面上方）1 位，台词框上的名牌（「星南」「ことね」）
      被当成标题条（Mac 12-01–12-07 也交了 LLM 7 次）。
    只看 kind=other、不危险的；画面上有 LOOKALIKE_STOP 的字（lookalike_blocked，NFKC + 大写后比）就不算。boxes 是整帧 (文字, (x1, y1, x2, y2))。不是返回 None。"""
    if dialog.get("kind") != "other" or dialog.get("danger"):
        return None
    if lookalike_blocked(t for t, _ in boxes) is not None:
        return None
    texts = [(t.replace(" ", ""), (b[1] + b[3]) // 2) for t, b in boxes]
    y = int(dialog.get("y") or 0)
    if any(t.startswith("パラメータボーナス") and abs(cy - y) <= LOOKALIKE_BONUS_DY for t, cy in texts):
        return "param_bonus"
    if y >= LOOKALIKE_TAG_MIN_Y and any(
        LOOKALIKE_CLEAR.search(t) and cy <= LOOKALIKE_CLEAR_MAX_Y for t, cy in texts
    ):  # 常读错：「オーディショ父クリア」「オーディショ父タリア」（RapidOCR 同一张帧两次读法不同）、「式験クリア」
        return "exam_clear"
    return None


def _hosted_ranking_title(boxes) -> bool:
    """只补充标题区的唯一名次语义，按钮、弹窗与后续读数仍用原框。"""
    from hiro.vision.localify_dict import match_active

    if not any(re.search(r"[0-9,]{3,}Pt", t, re.I) for t, _ in boxes):
        return False
    for text, box in boxes:
        if 100 <= (box[1] + box[3]) // 2 <= 300:
            hit = match_active(text, locale="zh-CN", rect=box)
            if hit is not None and hit.is_unique and hit.jp_label == "現在順位":
                return True
    return False


def _classify_page(img: MatLike, *, locale: str | None = None) -> tuple[str, dict] | None:
    from hiro.devices.dmm_locale import resolve_dmm_locale
    from hiro.vision.tower import tower_dialog, tower_page

    eff_locale = resolve_dmm_locale(locale)
    dialog = read_dialog(img) if eff_locale == "ja" else read_dialog(img, locale=eff_locale)
    if dialog is not None:
        boxes = _texts(img)
        if (what := dialog_lookalike(dialog, boxes)) is not None:
            return "TRANSITION", {"kind": "dialog_lookalike", "what": what, "title": dialog.get("title")}
        if (t := tower_dialog(dialog, boxes)) is not None:
            return t  # 偶像之路：层详情「条件」/ 再挑戦确认（和 H.I.F 的再挑戦確認同标题，按正文分开）
        if (
            "審査基準" in (dialog.get("title") or "")
            and (t := tower_page(img, boxes)) is not None
            and t[0] == "TOWER_FORMATION"
        ):
            # N228（12-05 Mac）：偶像之路空编成页上的橙色「審査基準」条下面是白底，白字占比在门槛边上，
            # 实机帧被当成弹窗标题条 → DIALOG，没有处理器、LLM 兜底说 stop，60 s 停机。只认空编成页（处理器只会停下说明、不点不写进度）；
            # 别的偶像之路页（结果页 / 名次页会记成绩、写进度）照旧走弹窗，免得真弹窗盖在上面时先写了进度（CodeRabbit #399）。
            # 12-08 Mac 66a1：编成已填好的出战编成页同样被当成弹窗（LLM 兜底判成「开始确认」stop，60 s 停机；早上 8fad 那次
            # LLM 点了挑戦する、loadout 没读到）。也放过：标题就是「審査基準」橙条本身，真弹窗有自己的标题，不会走到这里
            return t
        return "DIALOG", dialog
    boxes = _texts(img)
    texts = [t for t, _ in boxes]
    if (t := tower_page(img, boxes)) is not None:
        return t

    norm_boxes = boxes
    if eff_locale == "zh-CN":
        from hiro.vision.localify_dict import normalize_display_text

        norm_boxes = [(normalize_display_text(t, field_scope="general")[0].replace(" ", ""), b) for t, b in boxes]

    # 获得演出：名称栏居中、精确命中卡 / 饮料 / P 道具表（hiro.vision.deck.read_acquire_popup 同一规则）
    from hiro.vision.deck import ACQUIRE_BAR, read_acquire_popup

    if any(ACQUIRE_BAR[1] <= (b[1] + b[3]) // 2 <= ACQUIRE_BAR[3] for _, b in boxes):
        acquired = read_acquire_popup(img)
        if acquired is not None:
            return "ACQUIRE", acquired
    if _has(boxes, "開始確認", (0, 90)) and _has(boxes, "選抜試験メモリー") and _has(boxes, "本戦へ"):
        return "HIF_FINALS_START", read_finals_start(boxes, img)  # 本战开始确认：当前选中的选拔回忆
    if (
        eff_locale == "zh-CN"
        and _has(norm_boxes, "开始确认", (0, 90))
        and _has(norm_boxes, "选拔", (0, 1280))
        and (_has(norm_boxes, "前往本战") or _has(norm_boxes, "进入本战") or _has(norm_boxes, "本战"))
    ):
        return "HIF_FINALS_START", read_finals_start(boxes, img)
    if _has(boxes, "現在順位", (100, 300)) or (
        eff_locale == "zh-CN"
        and (
            _has(norm_boxes, "当前排名", (100, 300))
            or _has(norm_boxes, "当前顺位", (100, 300))
            or _hosted_ranking_title(boxes)
        )
    ):
        return "HIF_FINALS_RANKING", read_finals_ranking_page(img, boxes, locale=eff_locale)
    # Vision 会把大标题拆成两框、前半读歪（「不冬」「-性獲得」，A16 11-26 star_gain-00178）：后半「性獲得」在标题带里也算
    if (
        _has(boxes, "スター性獲得", (280, 520))
        or _has(boxes, "性獲得", (280, 520))
        or (eff_locale == "zh-CN" and _has(norm_boxes, "星性获得", (280, 520)))
    ):
        return "STAR_GAIN", read_star_gain(img)
    # 初 LEGEND 中間後「SELECT 獲得」：从几张 SSR 卡里选一张拿（左上标题「SELECT 獲得」、底部「SELECT 獲得」按钮，11-28 DMM）
    if any("獲得" in t and "SELECT" in t.upper() and b[3] <= 90 and b[0] < 200 for t, b in boxes) and _has(
        boxes, "獲得", (1100, 1220)
    ):
        return "LEGEND_CARD_PICK", {}
    # N.I.A P 道具（ポーチ）「スキルカードを選択してコピー」：左上标题「コピー」、底部「コピー」键（N171，12-03 Windows）
    if any(t.strip() == "コピー" and b[3] <= 90 and b[0] < 200 for t, b in boxes) and any(
        t.strip().endswith("コピー") and 1100 <= (b[1] + b[3]) // 2 <= 1220 for t, b in boxes
    ):
        return "SKILL_CARD_COPY", {}
    if (
        (_has(boxes, "突破ライン") and _has(boxes, "合格条件"))
        or _has(boxes, "優勝条件")
        or (
            eff_locale == "zh-CN"
            and ((_has(norm_boxes, "突破线") and _has(norm_boxes, "合格条件")) or _has(norm_boxes, "优胜条件"))
        )
    ):
        return "HIF_EXAM_BRIEFING", read_exam_briefing(img, boxes, locale=eff_locale)
    if _has(boxes, "カスタマイズ完了") or (eff_locale == "zh-CN" and _has(norm_boxes, "定制完成")):
        return "PITEM_CUSTOMIZE_DONE", {}
    if any(("カスタム" in t and "選択して" in t) for t in texts):
        return "PITEM_CUSTOMIZE", {}
    if _has(boxes, "完了", (40, 140)) and _has(boxes, "プロデュース", (0, 120)) and _has(boxes, "ファン数"):
        return "PRODUCE_END", {}
    if (
        eff_locale == "zh-CN"
        and _has(norm_boxes, "完成", (40, 140))
        and (_has(norm_boxes, "培育", (0, 120)) or _has(norm_boxes, "制作", (0, 120)))
        and _has(norm_boxes, "粉丝数")
    ):
        return "PRODUCE_END", {}
    if _has(boxes, "リタイア", (900, 1200)) and (_has(boxes, "P手帳", (900, 1200)) or _has(boxes, "中断", (900, 1200))):
        return "MENU", {"kind": "produce"}  # 培育中右下「≡」菜单（中断 / P手帳 / リタイア…）：关掉即可，绝不点リタイア
    if (
        eff_locale == "zh-CN"
        and (_has(norm_boxes, "退场", (900, 1200)) or _has(norm_boxes, "放弃培育", (900, 1200)))
        and (_has(norm_boxes, "P手册", (900, 1200)) or _has(norm_boxes, "中断", (900, 1200)))
    ):
        return "MENU", {"kind": "produce"}
    if any(re.search(r"\d+日目$", t) and b[3] <= LOG_HEADER_MAX_Y for t, b in boxes) and _log_close(img):
        return "PRODUCE_LOG", {
            "close": list(LOG_CLOSE)
        }  # 行动记录（底栏文档图标打开）：点 ✕ 关闭；KAA 会因「Pアイテム…を獲得」判成 SELECT_PITEM
    if (
        eff_locale == "zh-CN"
        and any(re.search(r"第\d+天$", t) and b[3] <= LOG_HEADER_MAX_Y for t, b in norm_boxes)
        and _log_close(img)
    ):
        return "PRODUCE_LOG", {"close": list(LOG_CLOSE)}
    from hiro.vision.customize import is_special_guidance, read_customize_result, read_special_guidance

    done = "".join(texts)
    if "カスタマイズしまし" in done:
        line = next((t for t in texts if "をカスタマイズ" in t), done)
        return "CUSTOMIZE_RESULT", read_customize_result(
            line
        )  # 「〜をカスタマイズしました」：点一下回到定制菜单（左上标签还在，先判这个）
    if eff_locale == "zh-CN":
        norm_done = "".join(t for t, _ in norm_boxes)
        if re.search(r"定制了|自定义了", norm_done):
            return "CUSTOMIZE_RESULT", read_customize_result(norm_done)
    if is_special_guidance(boxes):
        return "SPECIAL_GUIDANCE", read_special_guidance(img, boxes)
    if _has(boxes, "プロフィール") and _has(boxes, "名刺"):
        return "MENU", {"kind": "home"}
    if (
        eff_locale == "zh-CN"
        and (_has(norm_boxes, "个人资料") or _has(norm_boxes, "简介"))
        and _has(norm_boxes, "名片")
    ):
        return "MENU", {"kind": "home"}
    # 箱子名牌上的偶像名是大字（OCR 实测只读到「篠澤」，「さん」常读不出）
    if _has(boxes, "差し入れ", (0, 100)) and any(
        b[3] - b[1] >= 50 and 800 <= (b[1] + b[3]) // 2 <= 1000 for _, b in boxes
    ):
        return "GIFT", read_gift(img)  # 差し入れ礼物箱：点发光的礼物袋开箱（第四局 r4 在此停了 63 s）
    upgraded = next((t for t in texts if t.endswith("を強化しました")), None)
    if upgraded is not None:
        return "UPGRADE_RESULT", read_upgrade_result(upgraded, locale=eff_locale)
    if eff_locale == "zh-CN":
        upgraded_zh = next((t for t, _ in norm_boxes if "强化了" in t), None)
        if upgraded_zh is not None:
            return "UPGRADE_RESULT", read_upgrade_result(upgraded_zh, locale=eff_locale)
    kind = _transition_kind(boxes, locale=eff_locale)
    if kind is not None:
        return "TRANSITION", {"kind": kind}
    if (ev := event_dialogue(boxes, locale=eff_locale)) is not None:
        return "commu", ev
    return None


EVENT_SPEAKER_Y = (880, 980)  # 台词框左上的名字条（N.I.A 星南独白：「星南」在 y 927）
EVENT_LINE_Y = (960, 1130)  # 台词行
EVENT_TAP = (360, 1030)  # 点台词框推进
EVENT_BLOCK = ("SKIP", "早送", "AUTO", "ログ", "キャンセル", "決定", "次へ", "閉じる", "OK", "選択", "受け取")
ZH_EVENT_BLOCK = (
    "跳过",
    "快进",
    "自动",
    "日志",
    "取消",
    "确定",
    "决定",
    "下一步",
    "关闭",
    "选择",
    "领取",
    "主页",
    "首页",
)
EVENT_BUTTON_Y = (
    1070,
    1170,
)  # 台词框下面按钮的位置：这里有字（淡入中的「受け取る」等）就不是单纯台词，不点（点台词框会落在弹窗的勾选框附近）


CLOSE_GLYPHS = frozenset("×XxＸ✕✖✗")  # OCR 把覆盖层底部白色圆钮里的 ✕ 读成的字
CLOSE_GLYPH_XY = (360, 1190)  # 覆盖层底部中间 ✕ 圆钮的中心（同 rescue.CLOSE_TAP 一带）
CLOSE_GLYPH_TOL = 35  # 中心离 CLOSE_GLYPH_XY 这么近、框不超过 70 像素见方才算


def close_glyph_box(boxes) -> bool:
    """OCR 结果里有没有覆盖层底部中间 ✕ 圆钮读成的单字框（「×」「X」…，小框、中心在 CLOSE_GLYPH_XY 附近）。
    12-08 Windows DMM 本战续跑 5b49：首页「思ひ出衣装」活动介绍横幅，✕ 被读成文字框「×」——LLM 兜底把它当文字按钮拦了 tap_close，
    event_dialogue 又把横幅判成台词。boxes：[(text, box)] 或 [(text, conf, box)]。"""
    x0, y0 = CLOSE_GLYPH_XY
    for item in boxes:
        t, b = item[0], item[-1]
        t = str(t).replace(" ", "").replace("　", "")
        if len(t) != 1 or t not in CLOSE_GLYPHS:
            continue
        cx, cy = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
        if (
            abs(cx - x0) <= CLOSE_GLYPH_TOL
            and abs(cy - y0) <= CLOSE_GLYPH_TOL
            and b[2] - b[0] <= 70
            and b[3] - b[1] <= 70
        ):
            return True
    return False


def event_dialogue(boxes, *, locale: str | None = None) -> dict | None:
    """事件台词（页头、体力 / P 点、底栏饮料都还在，台词框上方有名字条，没有 SKIP / 早送り 底栏）：协调 11-18，N.I.A 第二局选了相談后
    星南独白判 unknown，24 秒停。初 / N.I.A / H.I.F 通用：判成 commu，带快速判页格式的点击（点台词框），主循环的 advance 照点。
    有 SKIP 底栏的剧情由 commu_skip 处理，有按钮字样的不算（选项 / 弹窗另有处理）。"""
    from hiro.devices.dmm_locale import resolve_dmm_locale

    eff_locale = resolve_dmm_locale(locale)
    if any(w in t.upper() if w.isascii() else w in t for t, _ in boxes for w in EVENT_BLOCK):
        return None
    if eff_locale == "zh-CN":
        from hiro.vision.localify_dict import normalize_display_text

        norm_all = [normalize_display_text(t, field_scope="general")[0].replace(" ", "") for t, _ in boxes]
        if any(w in nt for nt in norm_all for w in ZH_EVENT_BLOCK):
            return None
    if any(EVENT_BUTTON_Y[0] <= (b[1] + b[3]) // 2 <= EVENT_BUTTON_Y[1] for _, b in boxes):
        return None
    if close_glyph_box(boxes):
        return None  # 底部中间有 ✕ 圆钮：是覆盖层（首页公告 / 活动介绍横幅），不是台词（12-08 5b49）
    speaker_max_len = 10 if eff_locale == "zh-CN" else 8
    line_min_len = 2 if eff_locale == "zh-CN" else 6
    speaker = next(
        (
            t
            for t, b in boxes
            if 1 <= len(t.strip()) <= speaker_max_len
            and b[2] < 300
            and EVENT_SPEAKER_Y[0] <= (b[1] + b[3]) // 2 <= EVENT_SPEAKER_Y[1]
        ),
        None,
    )
    lines = [
        t
        for t, b in boxes
        if EVENT_LINE_Y[0] <= (b[1] + b[3]) // 2 <= EVENT_LINE_Y[1] and b[0] < 200 and len(t.strip()) >= line_min_len
    ]
    if speaker is None or not lines:
        return None
    fields = {"kind": "event_dialogue", "speaker": speaker.strip(), "text": "".join(lines)}
    return {**fields, "_quick": {"page": "commu", "tap": list(EVENT_TAP), "dispatch": None, "fields": fields}}


def _transition_kind(boxes, *, locale: str | None = None) -> str | None:
    from hiro.devices.dmm_locale import resolve_dmm_locale

    eff_locale = resolve_dmm_locale(locale)
    texts = [t for t, _ in boxes]
    if any("NOWLOADING" in t.upper().replace(".", "") for t in texts):
        return "loading"
    if _has(boxes, "パラメータボーナス") or _has(boxes, "親愛度ボーナス"):
        return "bonus_animation"
    if eff_locale == "zh-CN":
        from hiro.vision.localify_dict import normalize_display_text

        norm_boxes = [(normalize_display_text(t, field_scope="general")[0].replace(" ", ""), b) for t, b in boxes]
        if _has(norm_boxes, "属性加成") or _has(norm_boxes, "亲爱度加成") or _has(norm_boxes, "参数加成"):
            return "bonus_animation"
        if any(
            ("试验" in t or "考试" in t or "本战" in t)
            and ("距离" in t or "还有" in t)
            and 90 <= (b[1] + b[3]) // 2 <= 200
            for t, b in norm_boxes
        ) and not _has(norm_boxes, "审查基准"):
            return "day_countdown"
        if any(
            t in ("突破", "败退", "敗退") and b[3] - b[1] >= 60 and 820 <= (b[1] + b[3]) // 2 <= 1000
            for t, b in norm_boxes
        ):
            return "exam_result_anim"
    # 换日：「選抜試験1まで 5日」大字居中（选行动页左上角的同样文字很小、在 y<80）。要求同一框里有「試験」和「まで」：
    # 台词「いつまでも続けばいいのに」也含「まで」（数据确认 00016 误判）
    if any("試験" in t and "まで" in t and 90 <= (b[1] + b[3]) // 2 <= 200 for t, b in boxes) and not _has(
        boxes, "審査基準"
    ):
        return "day_countdown"
    if _has(boxes, "選抜試験", (650, 820)) and any(re.fullmatch(r"第\d回", t) for t in texts):
        return "exam_title"
    # 考场入场的「選抜試験1」大字：RapidOCR 常读不出艺术字数字，只剩「選抜試験」（大字高度和位置已经够区分）
    if any(
        # Vision 把艺术字后面的装饰读成「/」（「選抜試験1/」，A16 11-26）
        re.fullmatch(r"選抜試験\d?[/／|｜]?", t) and b[3] - b[1] >= 40 and 560 <= (b[1] + b[3]) // 2 <= 720
        for t, b in boxes
    ):
        return "exam_title"
    if any(t in ("突破", "敗退") and b[3] - b[1] >= 60 and 820 <= (b[1] + b[3]) // 2 <= 1000 for t, b in boxes):
        return "exam_result_anim"  # 结算前的「突破」大字动画
    return None


# ---------------------------------------------------------------- 页面字段
STAR_GAIN_BOX = (160, 560, 520, 880)  # 金字塔区域：左侧「+N」气泡、下方累计星数


def read_star_gain(img: MatLike) -> dict:
    """スター性獲得：{gain: 本次 +N, star: None, star_shown: 金字塔下的数字}。
    - gain 取金字塔左侧气泡里的「+N」（x 180–330）；背景里饮料说明的「+5」在更左边，不取（数据确认 00319/00320 曾误读成 5）。
    - 累计星数单独裁数字读（不含左侧星形图标）；淡出中的半透明数字读不成整串数字时给 None。
    - 累计星数会从旧值滚动到新值（00320 读到 150→165 途中的 159），单帧分不出是不是最终值：star 一律 None，
      画面上看到的数放在 star_shown（只供核对）；星数以选行动页的 star 为准。"""
    from hiro.vision.ocr import ocr_boxes

    x1, y1, x2, y2 = STAR_GAIN_BOX
    boxes = [
        (t.replace(" ", ""), (a + x1, b + y1, c + x1, d + y1)) for t, _, (a, b, c, d) in ocr_boxes(img[y1:y2, x1:x2])
    ]
    gains = [(b[3] - b[1], int(m.group(1))) for t, b in boxes
             if (m := re.fullmatch(r"[+＋](\d+)", t)) and 180 <= (b[0] + b[2]) // 2 <= 330 and 590 <= (b[1] + b[3]) // 2 <= 740]  # fmt: skip
    # 累计星数单独裁数字那一块读：左边的橙色星形图标会被认成「1」（90→190），右边的光圈弧线会被认成「-1」
    from hiro.vision.ocr import ocr

    shown = None
    for scale in (None, 2):  # 默认放大读不出时（RapidOCR 在 00320 上什么都没读到）换 2 倍再读一次
        text = "".join(
            t for t, _ in (ocr(img[775:840, 352:520]) if scale is None else ocr(img[775:840, 352:520], scale=scale))
        )
        if m := re.fullmatch(r"(\d{1,4})[)）]?", text.replace(" ", "")):
            shown = int(m.group(1))
            break
    return {"gain": max(gains)[1] if gains else None, "star": None, "star_shown": shown}


BRIEF_ROWS = {"Vo": 930, "Da": 1010, "Vi": 1090}  # 属性行中心 y（720x1280）
BRIEF_EXAM_BY_PARTICIPANTS = {128: 1, 64: 2, 32: 3}  # 选拔第几场 ← 参赛人数（briefing-1 / -2 / q17-427 核对过）


def _brief_pct(img: MatLike, digits: str, b) -> int | None:
    """说明页倍率 = 考试里各属性倍率的初值（reduce exam.attr_permil），读错会影响整场：OCR 与 ddddocr 一致才给。
    ddddocr 读「1413%」时末尾的「%」偶尔读成数字，所以只比前 len(OCR) 位。
    OCR 偶尔把左边的「>>」箭头读成一位数字粘在前面（q17 #431：「23029%」，ddddocr 3029）：去掉首位再比一次。"""
    from hiro.vision.digits import read_dddd

    x1, y1, x2, y2 = b
    dddd = read_dddd(img, (max(0, x1 - 4), max(0, y1 - 4), x2 + 4, y2 + 4))
    if dddd is None:
        return None
    # 反过来也会发生：RapidOCR 给的框更宽、把「>>」框进去了，ddddocr 读出的首位是箭头（2026-11-06：「1962%」→ 71962）
    reads = (str(dddd), str(dddd)[1:])
    return next((int(c) for c in (digits, digits[1:]) if len(c) >= 2 and any(r.startswith(c) for r in reads)), None)


BRIEF_ICON_X2 = 130  # 属性图标列右缘（图标框实测 x 76–113；属性值框右缘 ≥ 195）
BRIEF_PCT_COL = (296, 466)  # 倍率列的横坐标（「1413%」框 x 300–461）
BRIEF_PCT_RE = r"(\d{2,6})(?:[%“”\"]|$)"  # 倍率框：数字 +「%」（或读成引号的「%」）/ 行尾


def _brief_pct_merged(img: MatLike, row, cy: int) -> int | None:
    """Vision 把一整行连成一个框时（「具1219＞2408%」「（207623029%◎すばらしい！」，A16 11-26 q17-427）：
    取「%」前面那串数字，在倍率列的固定位置用 ddddocr 再读；取 ddddocr 读数开头对得上的最长后缀（至少两位）。"""
    from hiro.vision.digits import read_dddd

    runs = [(mm.group(1), b) for t, b in row if b[0] < BRIEF_PCT_COL[1] and b[2] > BRIEF_PCT_COL[0]
            and (mm := re.search(r"(\d{2,})%", t))]  # fmt: skip
    for digits, b in runs:
        # 按这个框自己的纵向中心读，不用固定行位置：整页往下偏十几像素时（12-07 SIMD 初 ことね：Vo 框中心 944、BRIEF_ROWS 930）
        # 固定窗口切掉半行，ddddocr 读成「2」
        mid = (b[1] + b[3]) // 2 if b[3] > b[1] else cy
        dddd = read_dddd(img, (BRIEF_PCT_COL[0], max(0, mid - 30), BRIEF_PCT_COL[1], mid + 30))
        if dddd is None:
            continue
        reads = (str(dddd), str(dddd)[1:])
        for k in range(min(len(digits), 6), 1, -1):
            c = digits[-k:]
            if not c.startswith("0") and any(r.startswith(c) for r in reads):
                return int(c)
    return None


def _cut_box(text: str, end: int, b, *, locale: str | None = None, max_x: int | None = None) -> tuple:
    """OCR 框裁剪：
    - ja 模式保持原字数比例裁剪（兼容已有日文回归样本）；
    - zh-CN 模式禁用按日文字符长度比例切中文，保留真实 OCR 框（仅按显式像素列上限 max_x 约束）。"""
    from hiro.devices.dmm_locale import resolve_dmm_locale

    if resolve_dmm_locale(locale) == "zh-CN":
        x1, y1, x2, y2 = b
        return (x1, y1, min(x2, max_x) if max_x is not None else x2, y2)
    if end >= len(text) or not text:
        return tuple(b)
    x1, y1, x2, y2 = b
    return (x1, y1, x1 + round((x2 - x1) * end / len(text)), y2)


def read_exam_briefing(img: MatLike, boxes, *, locale: str | None = None) -> dict:
    """考前说明页：{exam_no, rank_line, participants, star, star_ok, params{Vo,Da,Vi}, multiplier_pct{Vo,Da,Vi}, finals}。
    选拔是「合格条件 / 突破ライン」；本战是「優勝条件 / ラウンド1,2合計スコア 1位」（finals=True，exam_no / rank_line 为 None），版式相同。
    倍率是考试里各属性回合的得分倍率（与考试画面左上的 % 一致）。突破线 OCR 常把「64」读成「04」：
    参加人数必须是突破线的 2 倍（64/128、32/64），对不上时 rank_line 为 None。"""
    from hiro.devices.dmm_locale import resolve_dmm_locale

    eff_locale = resolve_dmm_locale(locale)
    norm_boxes = boxes
    if eff_locale == "zh-CN":
        from hiro.vision.localify_dict import normalize_display_text

        norm_boxes = [(normalize_display_text(t, field_scope="general")[0].replace(" ", ""), b) for t, b in boxes]
        line = next((t for t, _ in norm_boxes if "突破线" in t or "突破ライン" in t), "")
    else:
        line = next((t for t, _ in boxes if "突破ライン" in t), "")
    joined = " ".join(t for t, b in boxes if abs((b[1] + b[3]) // 2 - 635) <= 25)
    exam = re.search(r"(?:試験|试验|考试)\s*(\d)", line)
    m = re.search(r"(\d+)\s*/\s*(\d+)\s*人", joined)
    rank_line = participants = None
    if m:
        a, n = int(m.group(1)), int(m.group(2))
        participants = n
        rank_line = a if a * 2 == n else None
    params, mult = {}, {}
    for attr, cy in BRIEF_ROWS.items():
        row = [(t, b) for t, b in boxes if abs((b[1] + b[3]) // 2 - cy) <= 30]
        # macOS 27.2.1 的 Vision 会把属性图标读成一个字粘在数字前（「县879」，A16 11-26 briefing-2）。
        # 框右缘要越过图标列（BRIEF_ICON_X2）：SIMD 会把属性图标单独读成数字（「82」框 x 79–106，q17-121），不是属性值
        p = next(
            (
                int(mm.group(1))
                for t, b in row
                if (mm := re.fullmatch(r"\D?(\d{2,4})", t)) and b[0] < 230 and b[2] > BRIEF_ICON_X2
            ),
            None,
        )
        if p is None:
            # SIMD 把属性值、「>>」和倍率连成一个框（「568>>1413%」从 x=107 起，briefing-1；dmm qualifydmm1 00252 / 00468 同样）：
            # 取「>>」前面那串数字（倍率由下面的 _brief_pct_merged 另读）
            p = next(
                (
                    int(mm.group(1))
                    for t, b in row
                    if (mm := re.match(r"\D?(\d{2,4})\s*[>＞]", t.strip())) and b[0] < 230
                ),
                None,
            )
        # 「%」可能被漏认（RapidOCR：「1413%」→「1413」）；倍率列靠横坐标限定，和左边的属性值（< 230）分得开。
        # Vision 会把右边的评价标记连进同一个框（「1085%0」「1962%◎」），框也往左多框进「>>」（「21247% ◎」从 x=235 起）：
        # ja 有「%」时按字数比例截到「%」；zh-CN 使用真实 OCR 框与倍率列像素上限 BRIEF_PCT_COL[1]
        hit = next(
            (
                (mm.group(1), _cut_box(t.strip(), mm.end(), b, locale=eff_locale, max_x=BRIEF_PCT_COL[1]))
                for t, b in row
                if (mm := re.match(BRIEF_PCT_RE, t.strip())) and 230 <= b[0] <= 340
            ),
            None,
        )
        pct = _brief_pct(img, *hit) if hit else None
        if pct is None:
            pct = _brief_pct_merged(img, row, cy)
        params[attr], mult[attr] = p, pct
    star = next(
        (
            int(t)
            for t, b in boxes
            if re.fullmatch(r"\d{1,4}", t) and abs((b[1] + b[3]) // 2 - 852) <= 25 and b[0] < 230
        ),
        None,
    )
    # 「親愛度ボーナス」演出中倍率在往上跳（314% → 471% → 1413%），这时的数不是最终值
    animating = _has(boxes, "ボーナス") is not None or (
        eff_locale == "zh-CN" and (_has(norm_boxes, "加成") is not None or _has(norm_boxes, "奖励演出") is not None)
    )
    if animating:
        mult = dict.fromkeys(mult)
    exam_no = int(exam.group(1)) if exam else None
    if exam_no is None and rank_line is not None:
        # RapidOCR 把「選抜試験1突破ライン」读成「選抜試験突破ライン」（q17-123）：选拔三场的参赛人数固定 128 / 64 / 32
        exam_no = BRIEF_EXAM_BY_PARTICIPANTS.get(participants)
    star_ok = (
        True
        if (_has(boxes, "達成", (820, 880)) or (eff_locale == "zh-CN" and _has(norm_boxes, "达成", (820, 880))))
        else None
    )
    finals = _has(boxes, "優勝条件") is not None or (eff_locale == "zh-CN" and _has(norm_boxes, "优胜条件") is not None)
    return {
        "exam_no": exam_no,
        "rank_line": rank_line,
        "participants": participants,
        "star": star,
        "star_ok": star_ok,
        "params": params,
        "multiplier_pct": mult,
        "complete": not animating,
        "finals": finals,
    }


def read_upgrade_result(text: str, *, locale: str | None = None) -> dict:
    """「えいえいおーを強化しました」→ 强化前的卡名、card_id 与强化后的 upgrade（= 卡名里的「+」数 + 1）。卡名认不出时都给 None。"""
    from hiro.devices.dmm_locale import resolve_dmm_locale
    from hiro.vision.deck import card_from_name

    eff_locale = resolve_dmm_locale(locale)
    name = text.removesuffix("を強化しました")
    if eff_locale == "zh-CN" and name == text:
        from hiro.vision.localify_dict import normalize_display_text

        norm = normalize_display_text(text, field_scope="general")[0].replace(" ", "")
        m = re.match(r"^(?:已)?强化(?:了)?(.+?)(?:了)?$", norm)
        if norm.endswith("强化了"):
            name = norm.removesuffix("强化了").removeprefix("已").removesuffix("已")
        elif m:
            name = m.group(1)
        else:
            return {"name": None, "card_id": None, "upgrade": None, "text": text}
    card = card_from_name(name)
    if card:  # 认出了就用主数据卡名（RapidOCR 长音读成「一」：「えいえいお一」），保留 OCR 读到的「+」
        name = card["name"] + "+" * card["upgrade"]
    return {
        "name": name,
        "card_id": card["card_id"] if card else None,
        "upgrade": card["upgrade"] + 1 if card else None,
        "text": text,
    }


LOG_HEADER_MAX_Y = 220  # 行动记录顶部「1日目」标题条（实测 y 137–166）
LOG_CLOSE = (360, 1160)  # 底部白色圆形 ✕
LOG_CLOSE_PROBE = (335, 1178, 385, 1196)  # ✕ 圆的下半截（白色面板之外）


def _log_close(img: MatLike) -> bool:
    x1, y1, x2, y2 = LOG_CLOSE_PROBE
    hsv = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
    return float(((hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 220)).mean()) >= 0.6


GIFT_REGION = (40, 520, 680, 1100)  # 礼物箱区域（720x1280）
GIFT_MIN_AREA = 1500


def read_gift(img: MatLike) -> dict:
    """差し入れ礼物箱：{bag: [x, y] 发光礼物袋（彩虹色）的中心 | None}。取高饱和、高亮的最大连通块。"""
    x1, y1, x2, y2 = GIFT_REGION
    hsv = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
    mask = ((hsv[:, :, 1] >= 120) & (hsv[:, :, 2] >= 200)).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, _, st, cent = cv2.connectedComponentsWithStats(mask)
    best = max(range(1, n), key=lambda i: st[i][cv2.CC_STAT_AREA], default=None)
    if best is None or st[best][cv2.CC_STAT_AREA] < GIFT_MIN_AREA:
        return {"bag": None}
    cx, cy = cent[best]
    return {"bag": [int(cx + x1), int(cy + y1)]}


def read_finals_ranking_page(img: MatLike, boxes, *, locale: str | None = None) -> dict:
    """本战名次页「現在順位」：已演出的人按名次从上到下（大字 1st / 2nd + 右下「399,645Pt」），玩家卡是青色底；
    还没演出时玩家卡在「NEXT」下面、没有分数。
    {entries: [{rank, score, me}], next: 有「NEXT」, my_score, rank（玩家已演出才有）, finals_round: 1 / 2 / None}。
    finals_round 按 NPC 目标分落在主数据哪一轮的区间（hif.finals_round_from_npc）。"""
    from hiro.devices.dmm_locale import resolve_dmm_locale
    from hiro.vision.hif import _result_score, finals_round_from_npc, read_retry  # noqa: F401

    eff_locale = resolve_dmm_locale(locale)
    title = next((t for t, b in boxes if "ラウンド" in t and "結果" in t), None)
    log_hit = _has(boxes, "ログ")
    if eff_locale == "zh-CN" and title is None:
        from hiro.vision.localify_dict import normalize_display_text

        norm_boxes = [(normalize_display_text(t, field_scope="general")[0].replace(" ", ""), b) for t, b in boxes]
        title = next((nt for nt, _ in norm_boxes if ("回合" in nt or "轮" in nt) and "结果" in nt), None)
        if log_hit is None:
            log_hit = _has(norm_boxes, "日志")
    if title is not None or log_hit is not None:
        return _read_round_result(
            img, boxes, title, locale=eff_locale
        )  # 演出后的结果页（轮次结果 / R2 后的最终页）：名次数字 + 分数，玩家行带「ログ」
    rows = sorted(((b[1] + b[3]) // 2, int(re.sub(r"\D", "", m.group(1)))) for t, b in boxes
                  if (m := re.search(r"([\d,]{3,})\s*[pP][tT]", t)))  # fmt: skip
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    entries = []
    for i, (y, score) in enumerate(rows):
        card = hsv[max(0, y - 150) : max(1, y - 20), 40:200]  # 分数在卡的右下角，卡左上是大字名次
        cyan = ((card[:, :, 0] >= 85) & (card[:, :, 0] <= 105) & (card[:, :, 1] >= 120) & (card[:, :, 2] >= 150)).mean()
        entries.append({"rank": i + 1, "name": None, "score": score, "me": bool(cyan >= 0.3)})
    me = next((e for e in entries if e["me"]), None)
    npc = [e["score"] for e in entries if not e["me"]]
    return {"kind": "standings", "score": me["score"] if me else None, "round_score": None,
            "entries": entries, "next": _has(boxes, "NEXT") is not None,
            "my_score": me["score"] if me else None, "rank": me["rank"] if me else None,
            "finals_round": finals_round_from_npc(npc), "round_result": None, "retry": None,
            "my_gain": None, "final": False, "outcome": None, "passed": None}  # fmt: skip


GAIN_PLUS_W = 14  # 加分前的「+」号宽（ddddocr 从它右边开始读）


def _gain_cut(img: MatLike, box, n_total: int, n_gain: int, *, locale: str | None = None) -> int | None:
    """「总分 +加分」框里加分（蓝色小字）开始的 x：框宽 35% 往右第一列蓝色像素；
    ja 找不到按字数比例估；zh-CN 禁用按字数比例切中文，找不到蓝色像素边界时返回 None。"""
    from hiro.devices.dmm_locale import resolve_dmm_locale

    x1, y1, x2, y2 = box
    start = x1 + (x2 - x1) * 35 // 100
    hsv = cv2.cvtColor(img[y1 + 8 : y2 - 8, start:x2], cv2.COLOR_BGR2HSV)
    blue = ((hsv[:, :, 0] >= 90) & (hsv[:, :, 0] <= 115) & (hsv[:, :, 1] >= 120) & (hsv[:, :, 2] >= 150)).sum(
        axis=0
    ) >= 3
    cols = np.where(blue)[0]
    if len(cols):
        return start + int(cols[0]) - 2
    if resolve_dmm_locale(locale) == "zh-CN":
        return None
    return x1 + round((x2 - x1) * n_total / (n_total + n_gain)) + 4


def _merged_gain(img: MatLike, listed: str, box, n_total: int, n_gain: int, *, locale: str | None = None) -> int | None:
    """加分（蓝色小字）三票取多数：整框 OCR 的「+」后段、只裁加分段放大 OCR、ddddocr（跳过「+」号，否则「+」常读成 4）。
    单次 OCR 常错一位（第二十一局重读：373,312→573,312、236,937→256,937、356,088→350,088）。
    ddddocr 位数与整框读数一致时直接用它：另两票都是 Vision OCR，会一起把蓝色小字的 6 读成 0（第二十九局 R2：402,477 两票 vs 462,477），
    人工核对的 7 例分歧里 ddddocr 都对（265,312 / 430,255 / 356,088 / 462,477 …）；位数对不上才退回多数票。"""
    from collections import Counter

    from hiro.vision.digits import read_dddd
    from hiro.vision.ocr import ocr

    _x1, y1, x2, y2 = box
    cut = _gain_cut(img, box, n_total, n_gain, locale=locale)
    if cut is None:
        return None
    crop = img[max(0, y1 - 6) : y2 + 6, cut : min(img.shape[1], x2 + 6)]
    again = re.sub(
        r"\D",
        "",
        "".join(t for t, _ in ocr(cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC), scale=1)),
    )
    dddd = read_dddd(img, (cut + GAIN_PLUS_W, max(0, y1 - 4), min(img.shape[1], x2 + 4), y2 + 4))
    d = str(dddd) if dddd is not None else None
    if d and listed and len(d) == len(listed) + 1 and d[0] == "4":
        d = d[1:]  # 「+」读成 4
    if d and listed and len(d) == len(listed):
        return int(
            d
        )  # ddddocr 优先：另两票同为 Vision OCR、会一起错（第二十九局 R2：两票 402,477、ddddocr 462,477 才对）
    votes = [listed or None, again or None, d]
    best, n = Counter(v for v in votes if v).most_common(1)[0] if any(votes) else (None, 0)
    return int(best) if best and n >= 2 else None


def _merged_total(
    img: MatLike, listed: str, box, n_total: int, n_gain: int, *, locale: str | None = None
) -> int | None:
    """「1,078,090+598,516」并在一个框里时的总分：整框 OCR 的总分段、只裁总分段放大 OCR（取「+」前）、ddddocr 三票取多数。"""
    from collections import Counter

    from hiro.vision.digits import read_dddd
    from hiro.vision.ocr import ocr

    x1, y1, _x2, y2 = box
    # 加分是蓝色小字、总分是白字：切在第一列蓝色像素之前（zh-CN 找不到蓝像素边界时返回 None，不用字数比例切）
    cut = _gain_cut(img, box, n_total, n_gain, locale=locale)
    if cut is None:
        return None
    crop = img[max(0, y1 - 6) : y2 + 6, max(0, x1 - 6) : cut]
    text = "".join(t for t, _ in ocr(cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC), scale=1))
    again = re.sub(r"\D", "", re.split(r"[+＋]", text)[0])
    dddd = read_dddd(img, (max(0, x1 - 4), max(0, y1 - 4), cut, y2 + 4))
    votes = [listed or None, again or None, str(dddd) if dddd is not None else None]
    best, n = Counter(v for v in votes if v).most_common(1)[0] if any(votes) else (None, 0)
    return int(best) if best and n >= 2 else None


def _row_name(boxes, score_box) -> str | None:
    """名次页一行的名字：分数正上方（约 55 像素）、左缘对齐的文字（「十王 星南」）。"""
    cy = (score_box[1] + score_box[3]) // 2
    hits = [(t, b) for t, b in boxes if 200 <= b[0] <= 420 and 25 <= cy - (b[1] + b[3]) // 2 <= 90
            and not re.search(r"\d{2}", t) and len(t) >= 2]  # fmt: skip
    return _idol_name(min(hits, key=lambda h: abs(cy - (h[1][1] + h[1][3]) // 2 - 55))[0]) if hits else None


@cache
def _idol_names() -> tuple[str, ...]:
    from hiro import master

    return tuple(r["lastName"] + r["firstName"] for r in master.rows("SELECT lastName, firstName FROM Character"))


def _idol_name(text: str) -> str | None:
    """OCR 名字 → 主数据角色名（「+王星南」→「十王星南」）：相似度 ≥ 0.6 的最像的一个，没有就 None（不猜）。"""
    from difflib import SequenceMatcher

    text = text.replace(" ", "")
    best = max(_idol_names(), key=lambda n: SequenceMatcher(None, text, n).ratio(), default=None)
    return best if best and SequenceMatcher(None, text, best).ratio() >= 0.6 else None


RESULT_SCORE_MAX = 2_999_999  # 本战两轮合计的上限（历史最高 1,303,847；NPC 约 108 万），超过一定是读错
RESULT_ROW_Y = (324, 503, 682)  # 结算页三行分数框的中心 y（10 张实机图 ±3 像素）


def _rank_by_row_y(cy: int) -> int | None:
    """名次大字没读到时按分数行的位置定名次。按行序数会在漏读一行时错位（Windows 第三局 r2 00228：倉本行没读到，我方第 3 被当成第 2）。"""
    return next((i + 1 for i, y in enumerate(RESULT_ROW_Y) if abs(cy - y) <= 40), None)


def _split_gain_box(boxes, b) -> tuple[str | None, tuple]:
    """最终页一行的总分和加分被 OCR 拆成两个框（Windows 第七局 r2 00312：「873,015」与「1274,711」，「+」读成「1」）：
    找同一行紧挨在总分框右边的数字框当加分，去掉读错的「+」（1 / 十 / +），返回 (加分文字, 合并后的框)。没有就 (None, b)。"""
    cy = (b[1] + b[3]) / 2
    for t, b2 in boxes:
        if b2 is b or not (-25 <= b2[0] - b[2] <= 30 and b2[2] > b[2] and abs((b2[1] + b2[3]) / 2 - cy) <= 15):
            continue
        g = re.fullmatch(r"[+＋十1]?\s*(\d{1,3}(?:[,、]\d{3})+)", t.replace(" ", ""))
        if g:
            return g.group(1).replace("、", ","), (b[0], min(b[1], b2[1]), b2[2], max(b[3], b2[3]))
    return None, b


def _read_round_result(img: MatLike, boxes, title: str | None, *, locale: str | None = None) -> dict:
    """本战演出后的名次页（结算页布局）：左侧名次数字、名字、分数（带逗号、无 Pt），玩家行白框 + 右侧「ログ」，左下再挑戦。
    - 轮次结果「H.I.F本戦 ラウンド1結果 現在順位」：每行一个分数；
    - R2 后的最终页「敗退（突破…）/ 現在順位」：每行「总分 +本轮加分」（OCR 常并成一个框「1,078,090+598,516」），final=True。
    分数（总分部分）三次读数取多数（hiro.vision.hif._result_score）；玩家行 = 与「ログ」同一行。"""
    from hiro.devices.dmm_locale import resolve_dmm_locale
    from hiro.vision.hif import _result_score, finals_round_from_npc, read_retry

    eff_locale = resolve_dmm_locale(locale)
    num = r"\d{1,3}(?:,\d{3})+"
    m = re.search(r"(?:ラウンド|第|回合|轮)\s*(\d)", title or "")
    log = next((b for t, b in boxes if t.startswith("ログ")), None)
    norm_boxes = boxes
    if eff_locale == "zh-CN":
        from hiro.vision.localify_dict import normalize_display_text

        norm_boxes = [(normalize_display_text(t, field_scope="general")[0].replace(" ", ""), b) for t, b in boxes]
        if log is None:
            log = next((b for nt, b in norm_boxes if nt.startswith("日志")), None)
    rows = []
    final_page = m is None  # 没有「ラウンドN」：R2 后的最终页，每行「总分 +加分」
    for t, b in boxes:
        t = re.sub(r"[、，.]", ",", t)  # 加分的逗号常读成「、」（「820,463+455、281」整行没对上，名次也跟着错位）
        # 加分的逗号 OCR 常漏（第二十一局 R2 我方行「1,045,084+504068」整行没对上 → 我方第 None 名）：加分部分允许没有逗号
        # 「+」常读错：「:」（main15 #280）、「#」（Windows 第三局 r2 00228，那一行整行丢了、名次跟着错）——分隔符收任意 1–2 个非数字字符
        mm = re.fullmatch(rf"({num})(?:\s*[^\d,\s]{{1,2}}\s*(\d{{1,3}}(?:,\d{{3}})+|\d{{1,7}}))?", t)
        if mm and 200 <= b[0] <= 420:
            gain = mm.group(2)
            if gain is None and final_page:
                gain, b = _split_gain_box(boxes, b)
            rows.append((b, mm.group(1), gain))
    rows.sort(key=lambda r: r[0][1])
    # 名次读左侧大字（1 / 2 / 3，与分数同一行），读不到再按行序
    digits = [(int(t), (b[1] + b[3]) // 2) for t, b in boxes if re.fullmatch(r"[1-9]", t) and b[2] <= 140]
    entries = []
    for i, (b, total, gain) in enumerate(rows):
        cy = (b[1] + b[3]) // 2
        rank = next((d for d, y in digits if abs(y - cy) <= 60), None) or _rank_by_row_y(cy) or i + 1
        if gain:
            score = _merged_total(img, re.sub(r"\D", "", total), b, len(total), len(gain) + 1, locale=eff_locale)
        else:
            score, _ = _result_score(img, re.sub(r"\D", "", total), b)
        if score is not None and score > RESULT_SCORE_MAX:
            score = None  # Windows 第四局 r2 00219：十王 1,079,363 读成 36350791（Mac 同一帧读对，复现不了），名次照用
        me = log is not None and abs((log[1] + log[3]) // 2 - (b[1] + b[3]) // 2) <= 50
        g = (
            _merged_gain(img, re.sub(r"\D", "", gain), b, len(total), len(gain) + 1, locale=eff_locale)
            if gain
            else None
        )
        entries.append({"rank": rank, "name": _row_name(boxes, b), "score": score, "gain": g, "me": me,
                        "round_score": g if g is not None else (score if m and m.group(1) == "1" else None)})  # fmt: skip
    me = next((e for e in entries if e["me"]), None)
    npc = [e["score"] for e in entries if not e["me"]]
    final = m is None
    outcome = next((t for t, b in boxes if t in ("敗退", "突破", "優勝", "準優勝") and b[1] < 160), None)
    outcome_map = {"敗退": False, "突破": True, "優勝": True, "準優勝": True}
    if eff_locale == "zh-CN" and outcome is None:
        zh_outcome = next((nt for nt, b in norm_boxes if nt in ("败退", "突破", "优胜", "准优胜") and b[1] < 160), None)
        if zh_outcome is not None:
            outcome = {"败退": "敗退", "突破": "突破", "优胜": "優勝", "准优胜": "準優勝"}[zh_outcome]
    rnd = int(m.group(1)) if m else None
    return {"kind": "round_result" if rnd else "final", "score": me["score"] if me else None, "round_score": me["round_score"] if me else None,
            "entries": entries, "next": False, "my_score": me["score"] if me else None, "rank": me["rank"] if me else None,
            "my_gain": me["gain"] if me else None, "finals_round": rnd if rnd else (2 if final else finals_round_from_npc(npc)),  # 最终页在 R2 之后
            "round_result": rnd, "final": final, "outcome": outcome, "retry": read_retry(img),
            "passed": outcome_map.get(outcome) if outcome else None}  # fmt: skip


def read_hud_resources(img: MatLike) -> dict:
    """培育页头部的体力 / P 点（选行动、轮间、特別指導同一位置）→ {stamina, max_stamina, produce_point}。
    三种读法（OCR / 游戏字体 / ddddocr）至少两票一致才用（游戏执行 fcff374：单次 OCR 偶有 340→540、320→525）；
    体力的 OCR 一票用 action.read_stamina（斜杠读成 1 / 0 时也能拆）。"""
    from collections import Counter

    from hiro.vision.action import POINTS_BOX, STAMINA_BOX, read_stamina
    from hiro.vision.digits import read_dddd, read_text
    from hiro.vision.ocr import ocr_line

    def vote(*values) -> int | None:
        votes = [v for v in values if v is not None]
        if not votes:
            return None
        best, n = Counter(votes).most_common(1)[0]
        return best if n >= 2 or (len(votes) == 1 and len(values) == 1) else None

    def font(box) -> int | None:
        t, _ = read_text(img, box)  # 「不确定」多半是斜杠 / 图标，数字本身仍可用作一票
        return int(t) if t.isdigit() else None

    x1, y1, x2, y2 = POINTS_BOX
    pt = re.search(r"\d+", ocr_line(img[y1:y2, x1:x2], scale=4, languages=("en-US",)))
    st = read_stamina(img)
    sx1, sy1, sx2, sy2 = STAMINA_BOX
    hp_box, max_box = (sx1, sy1, 380, sy2), (382, sy1, sx2, sy2)
    return {"stamina": vote(st[0] if st else None, font(hp_box), read_dddd(img, hp_box)),
            "max_stamina": vote(st[1] if st else None, read_dddd(img, max_box)),
            "produce_point": vote(int(pt.group()) if pt else None, font(POINTS_BOX), read_dddd(img, POINTS_BOX))}  # fmt: skip


def read_interval(img: MatLike) -> dict:
    """HIF_ROUND_INTERVAL（本战 R1 与 R2 之间）：头部体力 / P 点（read_hud_resources）+ 货架
    （hiro.vision.shop.read_interval_shelf，格式见 docs/llm-context.md）。货架没完整出现（入场过场、确认框盖住）时 interval=None、complete=False。
    dialog：盖在轮间上的确认框（read_dialog；「リフレッシュ確認」带 confirm = read_refresh_confirm），没有为 None。
    第十八局本战：刷新后弹「リフレッシュ確認」没人处理，轮间读数全 None 被当成「已不在轮间」（总控 2026-11-02）。"""
    from hiro.vision.shop import read_interval_shelf

    shelf = read_interval_shelf(img)
    return {**read_hud_resources(img), "interval": shelf["interval"] if shelf["complete"] else None, "complete": shelf["complete"],
            "dialog": overlay_dialog(img)}  # fmt: skip


def overlay_dialog(img: MatLike, *, locale: str | None = None) -> dict | None:
    """页面上盖着的确认框：先像素判标题条（约 20 ms，没有就不 OCR），有再 read_dialog；refresh_confirm 另读 confirm。"""
    from hiro.devices.dmm_locale import resolve_dmm_locale

    eff_locale = resolve_dmm_locale(locale)
    if dialog_header(img) is None:
        return None
    d = read_dialog(img) if eff_locale == "ja" else read_dialog(img, locale=eff_locale)
    if d is not None and d["kind"] == "refresh_confirm":
        d = {**d, "confirm": read_refresh_confirm(img, d["y"], locale=eff_locale)}
    return d


def read_comm_error(img: MatLike, header_y: int | None = None, *, locale: str | None = None) -> dict:
    """「通信エラー」→ {retry, title, close, forced_title, text}：按钮中心（没有为 None）。
    - 「通信中にエラーが発生しました」：「タイトルへ」/「リトライ」→ 点リトライ（这一款不点タイトルへ；只有登录失效款例外，见 hiro.loop.comm_error）；
    - 「時間が経っているのでタイトルに戻します」：只有「閉じる」→ forced_title=True，点閉じる后走 resume（标题 → 首页 → プロデュース再開）。
    第二十二局本战轮间（12:26）：前一种挂了 195 秒没人处理（总控 2026-11-03）。"""
    from hiro.devices.dmm_locale import resolve_dmm_locale
    from hiro.vision.ocr import ocr_boxes

    eff_locale = resolve_dmm_locale(locale)
    y0 = max(0, (header_y if header_y is not None else 970) + 30)
    boxes = [
        (t.replace(" ", ""), (b[0], b[1] + y0, b[2], b[3] + y0))
        for t, _, b in ocr_boxes(img[y0 : min(img.shape[0], y0 + 330)])
    ]

    def button(*words: str) -> list[int] | None:
        b = max((b for t, b in boxes if any(w in t for w in words)), key=lambda b: b[1], default=None)
        return [int((b[0] + b[2]) // 2), int((b[1] + b[3]) // 2)] if b else None

    if eff_locale == "zh-CN":
        from hiro.vision.localify_dict import normalize_display_text

        norm_boxes = [(normalize_display_text(t, field_scope="dialog")[0].replace(" ", ""), b) for t, b in boxes]

        def unique_button(*words: str, reject: tuple[str, ...] = ()) -> list[int] | None:
            hits = [
                b
                for nt, b in norm_boxes
                if any(w in nt for w in words)
                and not any(r in nt for r in reject)
                and len(nt) <= max(len(w) for w in words) + 2
            ]
            if len(hits) != 1:
                return None
            b = hits[0]
            return [int((b[0] + b[2]) // 2), int((b[1] + b[3]) // 2)]

        norm_text = "".join(nt for nt, _ in norm_boxes)
        retry = unique_button("重试", "リトライ", reject=("标题", "タイトル", "请", "是否", "?", "？"))
        close = unique_button("关闭", "閉じる", reject=("标题", "タイトル"))
        title = button("返回标题", "返回標題", "回到标题", "回到標題", "タイトルへ", "タイトルヘ")
        if title is None:
            title_hits = [b for nt, b in norm_boxes if any(w in nt for w in ("返回标题", "回到标题", "タイトルへ"))]
            if title_hits:
                b = max(title_hits, key=lambda x: x[1])
                title = [int((b[0] + b[2]) // 2), int((b[1] + b[3]) // 2)]
        text = "".join(t for t, _ in boxes)
        return {
            "retry": retry,
            "title": title,
            "close": close,
            "text": text,
            "forced_title": retry is None
            and (close is not None or any(k in norm_text for k in ("返回标题", "回到标题", "タイトルに戻"))),
        }

    text = "".join(t for t, _ in boxes)
    retry, close = button("リトライ"), button("閉じる")
    # 「へ」和片假名「ヘ」字形相同，RapidOCR 会读成后者（2026-11-06）
    return {"retry": retry, "title": button("タイトルへ", "タイトルヘ"), "close": close, "text": text,
            "forced_title": retry is None and (close is not None or "タイトルに戻" in text)}  # fmt: skip


RETRY_CANCEL, RETRY_OK = (215, 1160), (505, 1160)  # 「再挑戦確認」按钮（第二十局实测）


def read_retry_confirm(img: MatLike, header_y: int | None = None, *, locale: str | None = None) -> dict:
    """「再挑戦確認」→ {free, jewel, tickets_before, tickets_after, left, total, cancel, ok}。
    free：「本日あと1回無料」；jewel：正文出现「ジュエル」（用户规则：消耗ジュエル的再挑戦一律キャンセル）；
    tickets：「所持 267 → 267」（免费时不减）；left / total：「残り再挑戦回数 3/3」。
    zh-CN 模式禁用缺省坐标退路：读不到按钮返回 None，绝不凭默认坐标确认费用。"""
    from hiro.devices.dmm_locale import resolve_dmm_locale
    from hiro.vision.ocr import ocr_boxes

    eff_locale = resolve_dmm_locale(locale)
    y0 = max(0, (header_y if header_y is not None else 570) + 30)
    boxes = [
        (t.replace(" ", ""), (b[0], b[1] + y0, b[2], b[3] + y0))
        for t, _, b in ocr_boxes(img[y0 : min(img.shape[0], y0 + 650)])
    ]
    texts = [t for t, _ in boxes]
    own = next((b for t, b in boxes if "所持" in t), None)
    if eff_locale == "zh-CN":
        from hiro.vision.localify_dict import normalize_display_text

        norm_boxes = [(normalize_display_text(t, field_scope="dialog")[0].replace(" ", ""), b) for t, b in boxes]
        norm_texts = [nt for nt, _ in norm_boxes]
        own_zh = next((b for nt, b in norm_boxes if any(k in nt for k in ("持有", "拥有", "所持"))), None)
        nums = sorted(
            (b[0], int(nt))
            for nt, b in norm_boxes
            if re.fullmatch(r"\d{1,5}", nt) and own_zh and abs((b[1] + b[3]) // 2 - (own_zh[1] + own_zh[3]) // 2) <= 25
        )
        # 箭头合并框：「267→267」
        if len(nums) < 2 and own_zh is not None:
            for nt, b in norm_boxes:
                if abs((b[1] + b[3]) // 2 - (own_zh[1] + own_zh[3]) // 2) <= 25 and (
                    mm := re.search(r"(\d{1,5})\s*(?:→|->)\s*(\d{1,5})", nt)
                ):
                    nums = [(b[0], int(mm.group(1))), (b[2], int(mm.group(2)))]
                    break
        frac = next((re.search(r"(\d+)/(\d+)", nt) for nt in norm_texts if re.search(r"^\d+/\d+$", nt)), None)

        def unique_btn(*words: str) -> list[int] | None:
            hits = [b for nt, b in norm_boxes if any(nt == w or nt.endswith(w) for w in words)]
            if len(hits) != 1:
                return None
            b = hits[0]
            return [int((b[0] + b[2]) // 2), int((b[1] + b[3]) // 2)]

        free = any(("免费" in nt or "無料" in nt) for nt in norm_texts)
        jewel = any(any(pw in t or pw in nt for pw in ZH_PAID_WORDS) for t, nt in zip(texts, norm_texts))
        joined = "".join(norm_texts)
        retry_confusion = ("重试" in joined or "リトライ" in joined) and not ("再挑战" in joined or "再挑戦" in joined)
        return {
            "free": free,
            "jewel": jewel,
            "tickets_before": nums[0][1] if len(nums) >= 2 else None,
            "tickets_after": nums[-1][1] if len(nums) >= 2 else None,
            "left": int(frac.group(1)) if frac else None,
            "total": int(frac.group(2)) if frac else None,
            "cancel": unique_btn("取消", "キャンセル"),
            "ok": unique_btn("确定", "决定", "再挑战", "決定"),
            "ambiguous": (free and jewel) or retry_confusion,
            "retry_confusion": retry_confusion,
        }

    nums = sorted(
        (b[0], int(t))
        for t, b in boxes
        if re.fullmatch(r"\d{1,5}", t) and own and abs((b[1] + b[3]) // 2 - (own[1] + own[3]) // 2) <= 25
    )
    frac = next((re.search(r"(\d+)/(\d+)", t) for t in texts if re.search(r"^\d+/\d+$", t)), None)

    def button(word: str, default: tuple[int, int]) -> list[int]:
        b = max((b for t, b in boxes if t == word or t.endswith(word)), key=lambda b: b[1], default=None)
        return [int((b[0] + b[2]) // 2), int((b[1] + b[3]) // 2)] if b else list(default)

    return {"free": any("無料" in t for t in texts), "jewel": any(contains(t, "ジュエル") for t in texts),
            "tickets_before": nums[0][1] if len(nums) >= 2 else None, "tickets_after": nums[-1][1] if len(nums) >= 2 else None,
            "left": int(frac.group(1)) if frac else None, "total": int(frac.group(2)) if frac else None,
            "cancel": button("キャンセル", RETRY_CANCEL), "ok": button("決定", RETRY_OK)}  # fmt: skip


def read_refresh_confirm(img: MatLike, header_y: int | None = None, *, locale: str | None = None) -> dict:
    """「リフレッシュ確認」→ {p_before, p_after, cost, jewel, cancel, ok}。
    jewel：正文出现「ジュエル」（要花ジュエル的刷新，执行侧只能点キャンセル）；cancel / ok：「キャンセル」「更新する」按钮中心。
    zh-CN 模式禁用缺省坐标退路：读不到按钮返回 None，绝不凭默认坐标确认费用。"""
    from hiro.devices.dmm_locale import resolve_dmm_locale
    from hiro.vision.ocr import ocr_boxes

    eff_locale = resolve_dmm_locale(locale)
    y0 = max(0, (header_y if header_y is not None else 658) + 30)
    boxes = [
        (t.replace(" ", ""), (b[0], b[1] + y0, b[2], b[3] + y0))
        for t, _, b in ocr_boxes(img[y0 : min(img.shape[0], y0 + 600)])
    ]
    if eff_locale == "zh-CN":
        from hiro.vision.localify_dict import normalize_display_text

        norm_boxes = [(normalize_display_text(t, field_scope="dialog")[0].replace(" ", ""), b) for t, b in boxes]
        nums = sorted(((b[0], int(nt)) for nt, b in norm_boxes if re.fullmatch(r"\d{1,5}", nt)), key=lambda x: x[0])
        price_ambiguous = len(nums) != 2
        before, after = (nums[0][1], nums[-1][1]) if len(nums) == 2 else (None, None)

        def unique_btn(*words: str, min_y: int = 900) -> list[int] | None:
            hits = [
                b
                for nt, b in norm_boxes
                if (b[1] + b[3]) // 2 >= min_y
                and any((nt == w or nt.endswith(w)) and len(nt) <= len(w) + 2 for w in words)
            ]
            if len(hits) != 1:
                return None
            b = hits[0]
            return [int((b[0] + b[2]) // 2), int((b[1] + b[3]) // 2)]

        jewel = any(any(pw in t or pw in nt for pw in ZH_PAID_WORDS) for (t, _), (nt, _) in zip(boxes, norm_boxes))
        return {
            "p_before": before,
            "p_after": after,
            "cost": (before - after) if before is not None and after is not None else None,
            "jewel": jewel,
            "cancel": unique_btn("取消", "キャンセル"),
            "ok": unique_btn("更新", "刷新", "更新する"),
            "price_ambiguous": price_ambiguous,
        }

    nums = sorted(((b[0], int(t)) for t, b in boxes if re.fullmatch(r"\d{1,5}", t)), key=lambda x: x[0])
    before, after = (nums[0][1], nums[-1][1]) if len(nums) >= 2 else (None, None)

    def button(word: str, default: tuple[int, int]) -> list[int]:
        b = max(
            (b for t, b in boxes if word in t), key=lambda b: b[1], default=None
        )  # 按钮在最下面（正文也有「更新をします」）
        return [int((b[0] + b[2]) // 2), int((b[1] + b[3]) // 2)] if b else list(default)

    return {"p_before": before, "p_after": after, "cost": before - after if before is not None and after is not None else None,
            "jewel": any(contains(t, "ジュエル") for t, _ in boxes), "cancel": button("キャンセル", REFRESH_CANCEL), "ok": button("更新する", REFRESH_OK)}  # fmt: skip


def _growth_pct(text: str) -> float | None:
    """成长率「45.5%」（总是一位小数）。RapidOCR 会把小数点读成「:」「,」或读丢（DMM start-confirm-dmm1「ヘ455%」「〜44:4%」）。"""
    if m := re.search(r"(\d{1,2})\s*[.:,，．]\s*(\d)(?!\d)", text):
        return float(f"{m.group(1)}.{m.group(2)}")
    if m := re.search(r"(?<!\d)(\d{2})(\d)\s*%", text):
        return float(f"{m.group(1)}.{m.group(2)}")
    return None


def icon_runs(img: MatLike, box) -> list[tuple[int, int]]:
    """框里所有属性图标（粉 / 蓝 / 橙的实心圆：高饱和高亮的整列连成 ≥ 8 像素宽的一段）的 (左缘, 右缘) x，从左到右。
    判据同 tools/play_game.icon_right_edge。"""
    x1, y1, x2, y2 = (int(v) for v in box)
    roi = img[max(0, y1) : y2, max(0, x1) : x2]
    if roi.size == 0:
        return []
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    colored = ((hsv[:, :, 1] >= 120) & (hsv[:, :, 2] >= 150)).sum(axis=0) >= max(4, roi.shape[0] // 4)
    runs, start = [], None
    for i, on in enumerate([*colored.tolist(), False]):
        if on and start is None:
            start = i
        elif not on and start is not None:
            if i - start >= 8:
                runs.append((x1 + start, x1 + i - 1))
            start = None
    return runs


def _split_param_row(img: MatLike, box) -> list[tuple[int, int]]:
    """SIMD 把开始确认页相邻几项属性值连成一个框（「18281011」= 1828 + 1011，q16；「21451698731」整行三项，boost-dmm 12-08）：
    按框里的属性图标切开，每段（图标右缘到下一个图标左缘）单独 OCR。→ [(段中心 x, 值)]，读不出 2–4 位数的段不给。"""
    from hiro.vision.ocr import ocr

    x2, (y1, y2) = int(box[2]), (int(box[1]), int(box[3]))
    runs = icon_runs(img, box)
    ends = [a for a, _ in runs[1:]] + [x2]
    out = []
    for (_, b), e in zip(runs, ends):
        digits = "".join(re.sub(r"\D", "", t) for t, _ in ocr(img[y1:y2, b + 1 : e], scale=2))
        if 2 <= len(digits) <= 4:
            out.append(((b + 1 + e) // 2, int(digits)))
    return out


START_STAR_X0 = 484  # 开始确认页星数第一位的左缘（左边橙色圆形图标在 x 448–480，SIMD 的框会从 449 起把图标框进来）


def _star_cut_badge(img: MatLike, box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """星数右边紧挨着红色星形徽章（里面一个白色数字）。框的右半边里有红色整列时，框截到徽章左缘前、左缘不早于星数起点；
    没有徽章（Vision / RapidOCR 的框只框数字）原样返回。"""
    x1, y1, x2, y2 = box
    mid = (x1 + x2) // 2
    hsv = cv2.cvtColor(img[y1:y2, mid:x2], cv2.COLOR_BGR2HSV)
    red = ((hsv[:, :, 0] <= 8) | (hsv[:, :, 0] >= 170)) & (hsv[:, :, 1] >= 140) & (hsv[:, :, 2] >= 140)
    cols = np.flatnonzero(red.mean(axis=0) >= 0.25)
    if not len(cols):
        return box
    return (max(x1, START_STAR_X0), y1, mid + int(cols[0]) - 2, y2)


def read_finals_start(boxes, img: MatLike | None = None) -> dict:
    """本战「開始確認」页（H.I.F本戦へ 之前）：当前选中的那份选拔回忆的概要。
    {selected_memory: {idol, star, params{Vo,Da,Vi}, growth_pct{Vo,Da,Vi}, deck: None, pitems: None}, qualify_memories: None}。
    - 星星在三角徽章旁（y≈447）、属性一行（y≈496，从左到右 Vo / Da / Vi）、成长率一行（y≈524）；
    - 牌组网格的卡缩略图很小、现有样本只有 540x960 截图，deck / pitems 暂不读；
    - 可在多份回忆间切换的列表 / 详情页尚无样本，qualify_memories（docs/llm-context.md「QUALIFY_MEMORY」）为 None，已列入采样清单。"""

    def row(y_lo: int, y_hi: int, pattern: str) -> list[tuple[int, str]]:
        return sorted(
            ((b[0] + b[2]) // 2, t) for t, b in boxes if y_lo <= (b[1] + b[3]) // 2 <= y_hi and re.search(pattern, t)
        )

    nums = [int(re.sub(r"\D", "", t)) for _, t in row(482, 512, r"^\D?\d{2,4}$")]
    if len(nums) != 3 and img is not None:
        cells = [(x, int(re.sub(r"\D", "", t))) for x, t in row(482, 512, r"^\D?\d{2,4}$")]
        for t, b in boxes:
            if 482 <= (b[1] + b[3]) // 2 <= 512 and len(re.sub(r"\D", "", t)) > 4:
                cells += _split_param_row(img, b)
        nums = [v for _, v in sorted(cells)]
    pcts = [v for _, t in row(514, 540, r"\d") if (v := _growth_pct(t)) is not None]
    # 星数框允许多一位：SIMD 会把右边红色星形徽章里的「7」连进来（「701」→「7017」，下面按徽章截框重读）
    star_box = next(
        (
            b
            for t, b in boxes
            if 430 <= (b[1] + b[3]) // 2 <= 465 and re.fullmatch(r"\d{2,5}", t) and 440 <= (b[0] + b[2]) // 2 <= 600
        ),
        None,
    )
    star = next((int(t) for x, t in row(430, 465, r"^\d{2,4}$") if 440 <= x <= 600), None)
    from hiro.vision.ocr import engine

    if star_box is not None and img is not None and engine() != "vision":
        # RapidOCR 把「759」读成「159」（start-confirm-540）：同一框 ddddocr 再读，读得出就以它为准
        from hiro.vision.digits import read_dddd

        cut = _star_cut_badge(img, tuple(star_box))
        d = read_dddd(img, cut)
        if d is not None and 10 <= d <= 9999:
            star = d
        elif cut != tuple(star_box):
            star = None  # 框里连进了徽章、截框后又读不出：OCR 原文带着徽章的字，不能用
    idol = next(
        (t for t, b in boxes if b[0] >= 480 and 150 <= (b[1] + b[3]) // 2 <= 230 and not re.search(r"\d", t)), None
    )
    return {"selected_memory": {"idol": idol, "star": star,
                                "params": dict(zip(("Vo", "Da", "Vi"), nums)) if len(nums) == 3 else None,
                                "growth_pct": dict(zip(("Vo", "Da", "Vi"), pcts)) if len(pcts) == 3 else None,
                                "deck": None, "pitems": None},
            "qualify_memories": None}  # fmt: skip
