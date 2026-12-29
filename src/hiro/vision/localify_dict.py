"""GakuLocalify 本地资源读取、规整与上下文消歧索引（H2）。

只读取玩家本地已安装的 Hosted 资源（``PluginData/gakumas.localify/resource-index.json``、
活动包和 ``UserData/gakumas.localify/overrides/``），或仅用于离线审计的旧版
``gakumas-local/local-files`` 探针（``load_legacy_probe``）。不修改原始主数据库，
不做整屏字符串替换、自动反译或弱相似度第一名猜测。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from uuid import uuid4

from hiro.contracts.localization import (
    DictionaryState,
    LocalizationSourceKind,
    LocalizedTextHit,
    MatchStatus,
    ResourceEpoch,
    SemanticCandidate,
    SemanticContext,
)

SUPPORTED_INDEX_VERSIONS = frozenset({1, "1"})
UPDATE_SENTINELS = (".updating", "updating.lock", "resource-index.json.tmp", ".lock")
HOSTED_PLUGIN_DATA = Path("PluginData") / "gakumas.localify"
HOSTED_USER_OVERRIDES = Path("UserData") / "gakumas.localify" / "overrides"
INDEX_FILENAME = "resource-index.json"

# 简繁 / 日文异体 / 已验证的 OCR 误读字表（按单字精确映射，绝不把「破弃 / 废弃 / 放弃」互相折叠）。
_ZH_VARIANT_PAIRS: tuple[tuple[str, str], ...] = (
    # 高风险弹窗 / 按钮常见误读
    ("試", "试"),
    ("標", "标"),
    ("題", "题"),
    ("廃", "废"),
    ("廢", "废"),
    ("棄", "弃"),
    ("數", "数"),
    ("拠", "据"),
    ("據", "据"),
    ("確", "确"),
    ("認", "认"),
    ("購", "购"),
    ("買", "买"),
    ("賣", "卖"),
    ("寶", "宝"),
    ("場", "场"),
    ("結", "结"),
    ("開", "开"),
    ("關", "关"),
    ("閉", "闭"),
    ("體", "体"),
    ("無", "无"),
    ("為", "为"),
    ("與", "与"),
    ("選", "选"),
    ("擇", "择"),
    ("換", "换"),
    ("戰", "战"),
    ("驗", "验"),
    ("費", "费"),
    ("氣", "气"),
    ("動", "动"),
    ("獲", "获"),
    ("張", "张"),
    ("級", "级"),
    ("時", "时"),
    ("間", "间"),
    ("問", "问"),
    ("讀", "读"),
    ("價", "价"),
    ("錢", "钱"),
    ("飲", "饮"),
    ("進", "进"),
    ("還", "还"),
    ("對", "对"),
    ("應", "应"),
    ("實", "实"),
    ("際", "际"),
    ("現", "现"),
    ("發", "发"),
    ("處", "处"),
    ("態", "态"),
    ("優", "优"),
    ("勝", "胜"),
    ("敗", "败"),
    ("負", "负"),
    ("記", "记"),
    ("錄", "录"),
    ("練", "练"),
    ("續", "续"),
    ("繼", "继"),
    ("絕", "绝"),
    ("經", "经"),
    ("給", "给"),
    ("紅", "红"),
    ("約", "约"),
    ("紀", "纪"),
    ("細", "细"),
    ("終", "终"),
    ("組", "组"),
    ("織", "织"),
    ("編", "编"),
    ("頁", "页"),
    ("頂", "顶"),
    ("項", "项"),
    ("順", "顺"),
    ("須", "须"),
    ("預", "预"),
    ("頻", "频"),
    ("顏", "颜"),
    ("風", "风"),
    ("飛", "飞"),
    ("飾", "饰"),
    ("顯", "显"),
    ("檢", "检"),
    ("測", "测"),
    ("濟", "济"),
    ("滿", "满"),
    ("靈", "灵"),
    ("熱", "热"),
    ("愛", "爱"),
    ("環", "环"),
    ("電", "电"),
    ("碼", "码"),
    ("積", "积"),
    ("穩", "稳"),
    ("競", "竞"),
    ("簡", "简"),
    ("類", "类"),
    ("緊", "紧"),
    ("純", "纯"),
    ("紙", "纸"),
    ("繪", "绘"),
    ("統", "统"),
    ("維", "维"),
    ("綜", "综"),
    ("綠", "绿"),
    ("緩", "缓"),
    ("縮", "缩"),
    ("罰", "罚"),
    ("職", "职"),
    ("聯", "联"),
    ("腦", "脑"),
    ("藝", "艺"),
    ("節", "节"),
    ("範", "范"),
    ("藥", "药"),
    ("營", "营"),
    ("慮", "虑"),
    ("見", "见"),
    ("觀", "观"),
    ("規", "规"),
    ("視", "视"),
    ("覽", "览"),
    ("覺", "觉"),
    ("議", "议"),
    ("許", "许"),
    ("論", "论"),
    ("訪", "访"),
    ("證", "证"),
    ("評", "评"),
    ("訴", "诉"),
    ("詞", "词"),
    ("譯", "译"),
    ("詩", "诗"),
    ("該", "该"),
    ("詳", "详"),
    ("語", "语"),
    ("請", "请"),
    ("諸", "诸"),
    ("誰", "谁"),
    ("調", "调"),
    ("談", "谈"),
    ("謝", "谢"),
    ("譜", "谱"),
    ("貝", "贝"),
    ("財", "财"),
    ("責", "责"),
    ("賢", "贤"),
    ("貨", "货"),
    ("質", "质"),
    ("販", "贩"),
    ("貫", "贯"),
    ("貴", "贵"),
    ("貼", "贴"),
    ("貿", "贸"),
    ("資", "资"),
    ("賞", "赏"),
    ("賴", "赖"),
    ("贊", "赞"),
    ("贈", "赠"),
    ("輕", "轻"),
    ("載", "载"),
    ("較", "较"),
    ("輔", "辅"),
    ("遷", "迁"),
    ("遠", "远"),
    ("違", "违"),
    ("適", "适"),
    ("遞", "递"),
    ("遺", "遗"),
    ("郵", "邮"),
    ("鄰", "邻"),
    ("釋", "释"),
    ("鐘", "钟"),
    ("鋼", "钢"),
    ("銀", "银"),
    ("鎖", "锁"),
    ("銳", "锐"),
    ("鍵", "键"),
    ("鏡", "镜"),
    ("長", "长"),
    ("閃", "闪"),
    ("聞", "闻"),
    ("陽", "阳"),
    ("階", "阶"),
    ("陣", "阵"),
    ("陸", "陆"),
    ("險", "险"),
    ("隱", "隐"),
    ("難", "难"),
    ("額", "额"),
    ("館", "馆"),
    ("騎", "骑"),
    ("鮮", "鲜"),
    ("鳴", "鸣"),
    ("強", "强"),
    ("強", "强"),
    ("誤", "误"),
    ("錯", "错"),
    ("網", "网"),
    ("連", "连"),
    ("線", "线"),
    ("轉", "转"),
    ("輪", "轮"),
    ("輸", "输"),
    ("邊", "边"),
    ("過", "过"),
    ("達", "达"),
    ("補", "补"),
    ("計", "计"),
    ("設", "设"),
    ("讓", "让"),
    ("訓", "训"),
    ("績", "绩"),
    ("書", "书"),
    ("圖", "图"),
    ("園", "园"),
    ("圍", "围"),
    ("聖", "圣"),
    ("壞", "坏"),
    ("塊", "块"),
    ("報", "报"),
    ("備", "备"),
    ("頭", "头"),
    ("奪", "夺"),
    ("奮", "奋"),
    ("寬", "宽"),
    ("導", "导"),
    ("層", "层"),
    ("歲", "岁"),
    ("島", "岛"),
    ("帶", "带"),
    ("廣", "广"),
    ("庫", "库"),
    ("異", "异"),
    ("彈", "弹"),
    ("歸", "归"),
    ("憶", "忆"),
    ("懷", "怀"),
    ("總", "总"),
    ("惡", "恶"),
    ("驚", "惊"),
    ("慣", "惯"),
    ("戲", "戏"),
    ("戶", "户"),
    ("擴", "扩"),
    ("掃", "扫"),
    ("護", "护"),
    ("損", "损"),
    ("揮", "挥"),
    ("攝", "摄"),
    ("敵", "敌"),
    ("曉", "晓"),
    ("暫", "暂"),
    ("術", "术"),
    ("機", "机"),
    ("雜", "杂"),
    ("權", "权"),
    ("極", "极"),
    ("構", "构"),
    ("樣", "样"),
    ("樹", "树"),
    ("橋", "桥"),
    ("歡", "欢"),
    ("燒", "烧"),
    ("獵", "猎"),
    ("療", "疗"),
    ("盤", "盘"),
    ("蓋", "盖"),
    ("監", "监"),
    ("礎", "础"),
    ("種", "种"),
    ("筆", "笔"),
    ("個", "个"),
    ("們", "们"),
    ("來", "来"),
    ("後", "后"),
    ("裡", "里"),
    ("裏", "里"),
    ("這", "这"),
    ("從", "从"),
    ("會", "会"),
    ("對", "对"),
    ("說", "说"),
    ("話", "话"),
    ("學", "学"),
    ("習", "习"),
    ("課", "课"),
    ("講", "讲"),
    ("劇", "剧"),
    ("員", "员"),
    ("車", "车"),
    ("運", "运"),
    ("東", "东"),
    ("業", "业"),
    ("點", "点"),
    ("關", "关"),
    ("啟", "启"),
    ("聽", "听"),
    ("變", "变"),
    ("葉", "叶"),
    ("歷", "历"),
    ("衛", "卫"),
    ("單", "单"),
    ("華", "华"),
    ("眾", "众"),
    ("傷", "伤"),
    ("傳", "传"),
    ("億", "亿"),
    ("親", "亲"),
    ("產", "产"),
    ("舉", "举"),
    ("興", "兴"),
    ("樂", "乐"),
    ("鳥", "鸟"),
    ("魚", "鱼"),
    ("驅", "驱"),
    ("馬", "马"),
    ("羅", "罗"),
    ("緣", "缘"),
    ("壓", "压"),
    ("棄", "弃"),
    ("畫", "画"),
    ("彈", "弹"),
    ("專", "专"),
    ("撃", "击"),
    ("擊", "击"),
    ("還", "还"),
    ("退", "退"),
    ("當", "当"),
    ("與", "与"),
    ("經", "经"),
    ("捨", "舍"),
    ("刪", "删"),
    ("條", "条"),
    ("件", "件"),
)

VERIFIED_ZH_VARIANTS: dict[str, str] = dict(_ZH_VARIANT_PAIRS)
# 安全作用域：只对文本字段生效；number 作用域绝不做汉字映射。
FIELD_VARIANTS: dict[str, dict[str, str]] = {
    "general": VERIFIED_ZH_VARIANTS,
    "button": VERIFIED_ZH_VARIANTS,
    "dialog": VERIFIED_ZH_VARIANTS,
    "card_name": VERIFIED_ZH_VARIANTS,
    "number": {},
}

_PLACEHOLDER_RE = re.compile(r"\{[0-9A-Za-z_.:,-]+\}|%[0-9.]*[sdif]")
_TRUNCATION_MARKERS = ("...", "…")
_MINUS_CHARS = ("\u2212", "\u2013", "\u2014")
_HORIZONTAL_WS_RE = re.compile(r"[ \t\u3000]+")


_ACTIVE_LOCK = threading.RLock()
_ACTIVE_DICT: LocalifyDictionary | None = None


def _resolve_locale(locale: str | None = None) -> str:
    """解析目标语言：显式参数优先，否则读 HIRO_DMM_LOCALE，缺省 'ja'。"""
    if locale is not None:
        return locale.strip() or "ja"
    raw = os.environ.get("HIRO_DMM_LOCALE")
    return raw.strip() or "ja" if raw else "ja"


def is_zh_locale(locale: str | None = None) -> bool:
    """仅 zh* 语言允许访问 Hosted 中文词典与跳过日文简体折叠。"""
    return _resolve_locale(locale).lower().startswith("zh")


def _epoch_fp(epoch: Any) -> str:
    if isinstance(epoch, str):
        return epoch
    fp = getattr(epoch, "fingerprint", None)
    return str(fp()) if callable(fp) else str(epoch)


def set_active_dictionary(dic: LocalifyDictionary | None) -> LocalifyDictionary | None:
    """显式设置当前进程活动的只读 LocalifyDictionary（测试 / 启动入口调用）。"""
    global _ACTIVE_DICT
    with _ACTIVE_LOCK:
        _ACTIVE_DICT = dic
        return _ACTIVE_DICT


def active_dictionary(
    *,
    locale: str | None = None,
    require_ready: bool = True,
) -> LocalifyDictionary | None:
    """返回当前活动词典。

    ja（非 zh*）路径直接返回 None，不读取任何中文资源或文件。
    """
    if not is_zh_locale(locale):
        return None
    with _ACTIVE_LOCK:
        dic = _ACTIVE_DICT
    if dic is None:
        return None
    if require_ready and not dic.is_ready:
        return None
    return dic


def _signature(path: Path) -> tuple[int, int, int] | None:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


def current_dictionary(*, locale: str) -> LocalifyDictionary | None:
    """每次读页或写入前核对一次。更新中及更新后均需新任务重新加载。"""
    with _ACTIVE_LOCK:
        dic = active_dictionary(locale=locale)
        if dic is None:
            return None
        try:
            if all(_signature(p) == stamp for p, stamp in dic._watch.items()):
                return dic
        except OSError:
            pass
        return set_active_dictionary(None)


def start_task_dictionary(locale: str, install_dir: str | Path | None) -> str | None:
    """每个任务重新核对 Hosted 根目录。空指纹指示中文任务只允许诊断。"""
    set_active_dictionary(None)
    if locale != "zh-CN":
        return None
    raw = (os.environ.get("HIRO_LOCALIFY_ROOT") or "").strip()
    game = install_dir or (os.environ.get("HIRO_DMM_GAME_DIR") or "").strip()
    root = Path(raw).resolve() if raw else None
    if game and str(game) != "dmm-default":
        game_dir = Path(game).resolve()
        allowed = next(
            (
                game_dir / name
                for name in ("GakuLoader", "gakumas-local")
                if (game_dir / name / HOSTED_PLUGIN_DATA).is_dir()
            ),
            None,
        )
        if allowed is None or (root is not None and root not in (game_dir, allowed.resolve())):
            return ""
        root = allowed
    if root is None:
        return ""
    dic = configure_hosted_dictionary(root, locale=locale, session_id=uuid4().hex)
    return dic._epoch_fp if dic is not None and dic.is_ready else ""


def configure_hosted_dictionary(
    root: str | Path | None = None,
    *,
    locale: str | None = None,
    session_id: str = "default",
    jp_labels: Mapping[str, str] | None = None,
) -> LocalifyDictionary | None:
    """按语言与 Hosted 根目录加载并登记活动词典。

    非 zh* 语言（如 ja）立即返回 None，绝不访问磁盘或 Hosted 资源目录。
    """
    if not is_zh_locale(locale):
        return None
    set_active_dictionary(None)
    target = root if root is not None else os.environ.get("HIRO_LOCALIFY_ROOT")
    if not target:
        return None
    try:
        dic = LocalifyDictionary.load_hosted(Path(target), session_id=session_id, jp_labels=jp_labels)
    except OSError as exc:
        dic = LocalifyDictionary.unavailable(DictionaryState.UNAVAILABLE, str(exc), source_root=Path(target))
    set_active_dictionary(dic)
    return dic


def match_active(
    raw_text: str,
    *,
    locale: str | None = None,
    context: SemanticContext | None = None,
    source: str = "ocr",
    rect: tuple[int, int, int, int] = (0, 0, 0, 0),
    conf: float = 1.0,
    frame_seq: int | None = None,
    field_scope: str = "general",
    resource_key: str | None = None,
    master_id_hint: str | None = None,
    upgrade_hint: int | None = None,
    epoch: ResourceEpoch | str | None = None,
) -> LocalizedTextHit | None:
    """使用活动 Hosted 词典匹配单条文字。

    ja 路径返回 None；活动词典未就绪或 epoch 指纹不匹配时 fail-closed 返回 None。
    """
    dic = active_dictionary(locale=locale)
    if dic is None:
        return None
    if epoch is not None and dic._epoch_fp is not None and _epoch_fp(epoch) != dic._epoch_fp:
        return None
    return dic.match(
        raw_text,
        context=context,
        source=source,
        rect=rect,
        conf=conf,
        frame_seq=frame_seq,
        field_scope=field_scope,
        resource_key=resource_key,
        master_id_hint=master_id_hint,
        upgrade_hint=upgrade_hint,
    )


def normalize_display_text(
    text: str,
    *,
    field_scope: str = "general",
    apply_variants: bool = True,
    locale: str | None = None,
    context: SemanticContext | None = None,
    use_active_dict: bool = False,
    epoch: ResourceEpoch | str | None = None,
) -> tuple[str, tuple[str, ...]]:
    """规整显示文本并记录使用过的变体。

    保留：数字、负号、百分号、卡牌强化符 ``+``、占位符 ``{0}``/``%d`` 与多行次序。
    当 ``use_active_dict=True`` 且处于 ``zh*`` 语言、非 ``number`` 作用域时，仅在活动词典
    返回唯一命中（``UNIQUE``）时在 ``variants_used`` 附加 ``dict:<key>``，不静默替换原文或
    折叠歧义词 / 危险词。
    """
    if field_scope not in FIELD_VARIANTS:
        raise ValueError(f"未知 field_scope: {field_scope!r}")

    variants_used: list[str] = []
    # 统一换行符并按行去除首尾水平空白（绝不合并多行）
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out_lines: list[str] = []
    table = FIELD_VARIANTS[field_scope] if apply_variants else {}

    for line in lines:
        norm = unicodedata.normalize("NFKC", line)
        # 统一 Unicode 负号为 ASCII '-'，保留负号语义
        for mc in _MINUS_CHARS:
            if mc in norm:
                norm = norm.replace(mc, "-")
                variants_used.append(f"{mc}->-")
        norm = _HORIZONTAL_WS_RE.sub(" ", norm).strip()
        if table:
            buf: list[str] = []
            for ch in norm:
                mapped = table.get(ch)
                if mapped is not None and mapped != ch:
                    buf.append(mapped)
                    tag = f"{ch}->{mapped}"
                    if tag not in variants_used:
                        variants_used.append(tag)
                else:
                    buf.append(ch)
            norm = "".join(buf)
        out_lines.append(norm)

    normalized = "\n".join(out_lines)
    if use_active_dict and field_scope != "number":
        hit = match_active(normalized, locale=locale, context=context, field_scope=field_scope, epoch=epoch)
        if hit is not None and hit.is_unique and hit.matched is not None:
            tag = f"dict:{hit.matched.key}"
            if tag not in variants_used:
                variants_used.append(tag)
    return normalized, tuple(variants_used)


def extract_placeholders(text: str) -> tuple[str, ...]:
    return tuple(_PLACEHOLDER_RE.findall(text))


def format_placeholder_errors(jp_text: str | None, zh_text: str) -> list[str]:
    """检查格式串占位符是否对齐以及大括号是否配对。

    ``jp_text`` 为 None（如 ``localization.json`` 的点分键且未提供日文原文）时，只校验译文自身的大括号配对。
    """
    errs: list[str] = []
    if zh_text.count("{") != zh_text.count("}"):
        errs.append("zh unbalanced braces")
    if jp_text is None:
        return errs
    if jp_text.count("{") != jp_text.count("}"):
        errs.append("jp unbalanced braces")
    jp_ph = sorted(extract_placeholders(jp_text))
    zh_ph = sorted(extract_placeholders(zh_text))
    if jp_ph != zh_ph:
        errs.append(f"placeholder mismatch: jp={jp_ph} zh={zh_ph}")
    return errs


def similarity_warning(norm_text: str, known_texts: Iterable[str], *, threshold: float = 0.72) -> float | None:
    """弱匹配告警分数：仅用于提高风险或触发重读，绝不能用于自动选中第一名。"""
    if not norm_text:
        return None
    best = 0.0
    for other in known_texts:
        if other == norm_text:
            continue
        ratio = SequenceMatcher(None, norm_text, other).ratio()
        if ratio > best:
            best = ratio
    return round(best, 4) if best >= threshold else None


@dataclass(frozen=True)
class ContextRule:
    """一条针对高歧义资源键的上下文准入规则。"""

    semantic_id: str
    jp_label: str | None
    require_modal: bool = False
    control_path_substrings: tuple[str, ...] = ()
    regions: tuple[str, ...] = ()
    purposes: tuple[str, ...] = ()
    pages: tuple[str, ...] = ()
    module_hint: str = "vision/pages.py"

    def matches(self, ctx: SemanticContext | None) -> bool:
        if ctx is None:
            return False
        if self.require_modal and not ctx.modal:
            return False
        if self.pages and (ctx.page is None or ctx.page not in self.pages):
            return False
        slot_ok = False
        if self.control_path_substrings and ctx.control_path:
            cp = ctx.control_path.lower()
            if any(sub.lower() in cp for sub in self.control_path_substrings):
                slot_ok = True
        if self.regions and ctx.region and ctx.region.lower() in {r.lower() for r in self.regions}:
            slot_ok = True
        if self.purposes and ctx.purpose and ctx.purpose.lower() in {p.lower() for p in self.purposes}:
            slot_ok = True
        # 如果规则规定了至少一种槽位条件，必须满足其一
        if self.control_path_substrings or self.regions or self.purposes:
            return slot_ok
        return True


CONTEXT_RULES: dict[str, ContextRule] = {
    "common.cancel": ContextRule(
        semantic_id="common.cancel",
        jp_label="キャンセル",
        require_modal=True,
        control_path_substrings=("modal/cancel", "sheet/cancel", "dialog/cancel", "button_cancel"),
        regions=("modal_cancel", "dialog_cancel", "cancel_button"),
        purposes=("cancel",),
        module_hint="vision/pages.py",
    ),
    "common.menu.button_type.ProduceRetire": ContextRule(
        semantic_id="produce.retire",
        jp_label="リタイア",
        control_path_substrings=("menu/produce_retire", "produceretire"),
        regions=("menu_retire", "produce_menu"),
        purposes=("retire", "produce_retire"),
        pages=("menu", "produce_menu", "pause_menu"),
        module_hint="runtime/guard.py",
    ),
    "common.menu.button_type.CompetitionRetire": ContextRule(
        semantic_id="competition.retire",
        jp_label="リタイア",
        control_path_substrings=("competitionretire",),
        regions=("competition_menu_retire",),
        purposes=("competition_retire",),
        pages=("competition_menu", "competition_exam"),
        module_hint="runtime/guard.py",
    ),
    "common.finish": ContextRule(
        semantic_id="common.finish",
        jp_label="終了",
        control_path_substrings=("finish", "complete", "result/close"),
        regions=("finish_button", "result_finish"),
        purposes=("finish", "complete"),
        module_hint="vision/pages.py",
    ),
    "common.back_key.application_quit.button_quit": ContextRule(
        semantic_id="app.quit",
        jp_label="終了",
        require_modal=True,
        control_path_substrings=("application_quit", "button_quit"),
        regions=("quit_button",),
        purposes=("quit", "exit_app"),
        module_hint="runtime/guard.py",
    ),
    "common.network.retry": ContextRule(
        semantic_id="network.retry",
        jp_label="リトライ",
        require_modal=True,
        control_path_substrings=("network/retry", "comm_error/retry", "button_retry"),
        regions=("comm_error_retry", "modal_retry"),
        purposes=("retry", "network_retry"),
        module_hint="loop/comm_error.py",
    ),
    "common.network.error.to_title": ContextRule(
        semantic_id="network.to_title",
        jp_label="タイトルへ",
        require_modal=True,
        control_path_substrings=("to_title", "return_title", "button_title"),
        regions=("comm_error_title", "modal_to_title"),
        purposes=("to_title", "return_title"),
        module_hint="loop/comm_error.py",
    ),
    "produce.multi_device.confirm.button.ok": ContextRule(
        semantic_id="produce.multi_device.start",
        jp_label="開始する",
        require_modal=True,
        control_path_substrings=("multi_device", "confirm/ok", "button_ok"),
        regions=("modal_confirm", "multi_device_ok"),
        purposes=("multi_device_start",),
        module_hint="runtime/opening.py",
    ),
}

_STORY_PAGES = frozenset({"story", "adv", "scenario", "cutscene"})
_STORY_REGIONS = frozenset({"story_body", "dialogue", "adv_text", "subtitle"})


def _is_story_context(ctx: SemanticContext | None) -> bool:
    if ctx is None:
        return False
    return (
        (ctx.purpose or "").lower() == "story"
        or (ctx.page or "").lower() in _STORY_PAGES
        or (ctx.region or "").lower() in _STORY_REGIONS
    )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_dir(root: Path) -> str:
    if not root.is_dir():
        return "none"
    h = hashlib.sha256()
    for p in sorted(x for x in root.rglob("*") if x.is_file()):
        rel = p.relative_to(root).as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(_sha256_file(p).encode("ascii"))
        h.update(b"\n")
    return h.hexdigest()


def _safe_resolve(base: Path, rel_or_abs: str) -> Path | None:
    """解析路径并拒绝越出 base 目录的路径穿越。"""
    candidate = Path(rel_or_abs)
    resolved_base = base.resolve()
    resolved = candidate.resolve() if candidate.is_absolute() else (resolved_base / candidate).resolve()
    try:
        resolved.relative_to(resolved_base)
    except ValueError:
        return None
    return resolved


def _read_json_obj(path: Path) -> tuple[Any | None, str | None]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as e:
        return None, f"unreadable:{path.name}:{e}"
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        return None, f"corrupt_json:{path.name}:{e}"
    return data, None


def _master_table_entries(
    table_name: str,
    data: Any,
    *,
    origin: str,
) -> tuple[list[SemanticCandidate], str | None]:
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        return [], f"invalid_master_table:{table_name}"
    raw_rules = data.get("rules")
    rules: dict[str, Any] = raw_rules if isinstance(raw_rules, dict) else {}
    raw_pks = rules.get("primaryKeys")
    primary_keys: list[Any] = raw_pks if isinstance(raw_pks, list) else ["id"]
    is_card_multi = table_name == "ProduceCard" or (len(primary_keys) > 1 and "upgradeCount" in primary_keys)
    kind = LocalizationSourceKind.CARD_MULTI_KEY if is_card_multi else LocalizationSourceKind.KEYED
    out: list[SemanticCandidate] = []
    for row in data["data"]:
        if not isinstance(row, dict):
            continue
        rid = str(row["id"]) if "id" in row and row["id"] is not None else None
        if rid is None:
            continue
        upgrade = row.get("upgradeCount")
        upgrade_int = int(upgrade) if isinstance(upgrade, int) and not isinstance(upgrade, bool) else None
        key = f"{table_name}:{rid}" + (f"+{upgrade_int}" if upgrade_int is not None else "")
        display = _extract_master_display(table_name, row)
        if not display:
            continue
        out.append(
            SemanticCandidate(
                key=key,
                jp_text=None,
                semantic_id=rid,
                source_kind=kind,
                origin=origin,
                display_text=display,
                master_id=rid,
                table=table_name,
                upgrade_count=upgrade_int,
            )
        )
    return out, None


def _extract_master_display(table_name: str, row: Mapping[str, Any]) -> str:
    if table_name == "Character":
        last = str(row.get("lastName") or "").strip()
        first = str(row.get("firstName") or "").strip()
        return f"{last}{first}".strip()
    for field in ("name", "title", "label"):
        val = row.get(field)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _entry_source_kind(rel_name: str, jp_key: str, zh_val: str) -> LocalizationSourceKind:
    lower = rel_name.lower()
    if (
        lower.endswith(".fmt.json")
        or _PLACEHOLDER_RE.search(zh_val)
        or (lower != "localization.json" and _PLACEHOLDER_RE.search(jp_key))
    ):
        return LocalizationSourceKind.FORMAT
    if lower == "localization.json":
        return LocalizationSourceKind.KEYED
    return LocalizationSourceKind.RAW_JP


def _candidate_semantic_id(key: str, jp_labels: Mapping[str, str] | None) -> tuple[str | None, str | None]:
    rule = CONTEXT_RULES.get(key)
    jp = (jp_labels or {}).get(key)
    if rule is not None:
        return rule.semantic_id, jp if jp is not None else rule.jp_label
    return key if "." in key else None, jp


def _load_pack_layers(
    pack_dir: Path,
    *,
    origin: str,
    kv_entries: dict[str, SemanticCandidate],
    master_tables: dict[str, list[SemanticCandidate]],
    jp_labels: Mapping[str, str] | None,
    format_errs: list[dict[str, Any]],
    watch: dict[Path, tuple[int, int, int] | None] | None = None,
) -> str | None:
    if not pack_dir.is_dir():
        return f"missing_pack_dir:{pack_dir.name}"

    # Key-value JSON: localization.json / generic.json / genericTrans/*.json
    kv_files: list[Path] = []
    for single in ("localization.json", "generic.json"):
        p = pack_dir / single
        if p.is_file():
            kv_files.append(p)
    generic_dir = pack_dir / "genericTrans"
    if generic_dir.is_dir():
        kv_files.extend(sorted(p for p in generic_dir.rglob("*.json") if p.is_file()))

    if watch is not None:
        for path in (pack_dir, generic_dir, pack_dir / "masterTrans", *kv_files):
            watch[path] = _signature(path)
    for path in kv_files:
        data, err = _read_json_obj(path)
        if err is not None:
            return err
        if not isinstance(data, dict):
            return f"invalid_kv_json:{path.name}"
        rel_name = path.name
        for k, v in data.items():
            if not isinstance(k, str) or not isinstance(v, str):
                continue
            kind = _entry_source_kind(rel_name, k, v)
            is_keyed_file = rel_name.lower() == "localization.json"
            jp_text: str | None = (
                None
                if is_keyed_file
                else (k if kind in (LocalizationSourceKind.RAW_JP, LocalizationSourceKind.FORMAT) else None)
            )
            sem_id, jp_from_rule = _candidate_semantic_id(k, jp_labels)
            if jp_text is None:
                jp_text = (jp_labels or {}).get(k) if is_keyed_file else jp_from_rule
            if kind is LocalizationSourceKind.FORMAT:
                errs = format_placeholder_errors(jp_text, v)
                if errs:
                    format_errs.append({"key": k, "file": path.name, "origin": origin, "errors": errs})
            if jp_text is None and is_keyed_file:
                jp_text = jp_from_rule
            kv_entries[k] = SemanticCandidate(
                key=k,
                jp_text=jp_text,
                semantic_id=sem_id,
                source_kind=kind,
                origin=origin,
                display_text=v,
                table=rel_name,
            )

    # masterTrans/*.json: 按文件名整表覆盖（绝不做行级合并）
    master_dir = pack_dir / "masterTrans"
    if master_dir.is_dir():
        for path in sorted(p for p in master_dir.glob("*.json") if p.is_file()):
            if watch is not None:
                watch[path] = _signature(path)
            data, err = _read_json_obj(path)
            if err is not None:
                return err
            table_name = path.stem
            rows, terr = _master_table_entries(table_name, data, origin=origin)
            if terr is not None:
                return terr
            master_tables[table_name] = rows

    return None


def _resolve_font_info(
    index_data: Mapping[str, Any],
    base_root: Path,
    overrides_dir: Path,
) -> tuple[str | None, str | None]:
    """字体按文件级覆盖优先，返回 (font_path, font_digest)。"""
    override_fonts = overrides_dir / "fonts"
    if override_fonts.is_dir():
        files = sorted(p for p in override_fonts.iterdir() if p.is_file())
        if files:
            return files[0].as_posix(), _sha256_file(files[0])
    for name in ("fontPath", "font", "font_path"):
        raw = index_data.get(name)
        if isinstance(raw, str) and raw.strip():
            resolved = _safe_resolve(base_root, raw.strip())
            if resolved is not None and resolved.is_file():
                # 如果 overrides 根下有同名字体文件，优先用覆盖文件
                ov_same = overrides_dir / resolved.name
                if ov_same.is_file():
                    return ov_same.as_posix(), _sha256_file(ov_same)
                return resolved.as_posix(), _sha256_file(resolved)
            return raw.strip(), "missing"
    return None, None


class LocalifyDictionary:
    """只读本地化词典与上下文消歧器。"""

    def __init__(
        self,
        *,
        state: DictionaryState,
        epoch: ResourceEpoch | None,
        entries: list[SemanticCandidate],
        format_errors: list[dict[str, Any]],
        error: str | None = None,
        is_legacy_probe: bool = False,
        source_root: Path | None = None,
    ) -> None:
        self._watch: dict[Path, tuple[int, int, int] | None] = {}
        self.state = state
        self.epoch = epoch
        self._epoch_fp: str | None = epoch.fingerprint() if epoch is not None else None
        self.error = error
        self.is_legacy_probe = is_legacy_probe
        self.source_root = source_root
        self._entries = tuple(entries)
        self._format_errors = tuple(format_errors)
        self._by_key: dict[str, SemanticCandidate] = {}
        by_norm: dict[str, list[SemanticCandidate]] = defaultdict(list)
        by_raw: dict[str, list[SemanticCandidate]] = defaultdict(list)

        for cand in self._entries:
            self._by_key[cand.key] = cand
            disp = cand.display_text
            if not disp:
                continue
            by_raw[disp].append(cand)
            norm, _ = normalize_display_text(disp, field_scope="general")
            if norm:
                by_norm[norm].append(cand)

        self._by_norm: dict[str, tuple[SemanticCandidate, ...]] = {k: tuple(v) for k, v in by_norm.items()}
        self._by_raw: dict[str, tuple[SemanticCandidate, ...]] = {k: tuple(v) for k, v in by_raw.items()}
        self._norm_keys: tuple[str, ...] = tuple(self._by_norm.keys())

    @property
    def is_ready(self) -> bool:
        return self.state is DictionaryState.READY

    @property
    def entries(self) -> tuple[SemanticCandidate, ...]:
        return self._entries

    @property
    def format_errors(self) -> tuple[dict[str, Any], ...]:
        return self._format_errors

    @classmethod
    def unavailable(
        cls,
        state: DictionaryState,
        error: str,
        *,
        source_root: Path | None = None,
        is_legacy_probe: bool = False,
    ) -> LocalifyDictionary:
        return cls(
            state=state,
            epoch=None,
            entries=[],
            format_errors=[],
            error=error,
            is_legacy_probe=is_legacy_probe,
            source_root=source_root,
        )

    @classmethod
    def load_hosted(
        cls,
        root: Path,
        *,
        session_id: str = "default",
        jp_labels: Mapping[str, str] | None = None,
    ) -> LocalifyDictionary:
        """从 Hosted 布局加载词典（支持传入游戏根目录或 ``GakuLoader`` 目录）。"""
        root = Path(root)
        loader_root = root / "GakuLoader" if (root / "GakuLoader").is_dir() else root
        plugin_data = loader_root / HOSTED_PLUGIN_DATA
        overrides_dir = loader_root / HOSTED_USER_OVERRIDES
        index_path = plugin_data / INDEX_FILENAME

        if not plugin_data.is_dir():
            return cls.unavailable(DictionaryState.UNAVAILABLE, "missing_plugin_data", source_root=loader_root)

        loc_cfg_path = loader_root / "Configs" / "gakumas.localify" / "localization.json"
        watch = {p: _signature(p) for p in (index_path, loc_cfg_path, plugin_data, overrides_dir)}
        for sentinel in UPDATE_SENTINELS:
            if (plugin_data / sentinel).exists() or (overrides_dir / sentinel).exists():
                return cls.unavailable(
                    DictionaryState.UPDATING, f"update_in_progress:{sentinel}", source_root=loader_root
                )

        if not index_path.is_file():
            return cls.unavailable(DictionaryState.UNAVAILABLE, "missing_resource_index", source_root=loader_root)

        index_data, err = _read_json_obj(index_path)
        if err is not None:
            return cls.unavailable(DictionaryState.CORRUPT, err, source_root=loader_root)
        if not isinstance(index_data, dict):
            return cls.unavailable(DictionaryState.CORRUPT, "resource_index_not_object", source_root=loader_root)

        if index_data.get("updating") is True or str(index_data.get("status") or "").lower() == "updating":
            return cls.unavailable(DictionaryState.UPDATING, "index_status_updating", source_root=loader_root)

        version = index_data.get("schemaVersion", index_data.get("version"))
        if index_data.get("locale", "zh-CN") != "zh-CN":
            return cls.unavailable(DictionaryState.CORRUPT, "locale_mismatch", source_root=loader_root)
        if not isinstance(version, (str, int)) or version not in SUPPORTED_INDEX_VERSIONS:
            return cls.unavailable(
                DictionaryState.UNKNOWN_VERSION,
                f"unsupported_index_version:{version!r}",
                source_root=loader_root,
            )

        raw_text_packs = index_data.get("textPacks") or index_data.get("activeTextPacks") or []
        if isinstance(raw_text_packs, str):
            raw_text_packs = [raw_text_packs]
        if not isinstance(raw_text_packs, list):
            return cls.unavailable(DictionaryState.CORRUPT, "invalid_text_packs", source_root=loader_root)

        raw_tex_packs = index_data.get("texturePacks") or index_data.get("activeTexturePacks") or []
        if isinstance(raw_tex_packs, str):
            raw_tex_packs = [raw_tex_packs]
        if not isinstance(raw_tex_packs, list):
            return cls.unavailable(DictionaryState.CORRUPT, "invalid_texture_packs", source_root=loader_root)

        # 兼容 Hosted LocalifyDataTool v2 真实索引格式：{activeTranslation: {id, source}, activeTexture: {id, source}, sets: [...]}
        def _resolve_hosted_active_dir(active: Any, *, sub: str) -> tuple[Path | None, str, str, str | None]:
            if not isinstance(active, dict):
                return None, "", "", None
            act_id = str(active.get("id") or "").strip()
            act_src = str(active.get("source") or "").strip().lower()
            if not act_id:
                return None, "", "", None
            if act_src == "legacy":
                base = loader_root / "UserData" / "gakumas.localify" / "legacy-import"
                resolved = _safe_resolve(base, act_id)
            elif act_src in ("pack", "managed", "packs"):
                base = plugin_data / "packs"
                resolved = _safe_resolve(base, act_id)
            else:
                return None, act_id, act_src, f"unknown_active_source:{act_src!r}"
            if resolved is None:
                return None, act_id, act_src, f"path_escape:{act_src}/{act_id}"
            candidate = resolved / sub
            if candidate.is_dir():
                return candidate, act_id, act_src, None
            if resolved.is_dir():
                return resolved, act_id, act_src, None
            return None, act_id, act_src, f"missing_active_dir:{act_src}/{act_id}"

        loc_cfg: dict[str, Any] = {}
        if loc_cfg_path.is_file():
            cfg_data, cfg_err = _read_json_obj(loc_cfg_path)
            if cfg_err is not None:
                return cls.unavailable(DictionaryState.CORRUPT, cfg_err, source_root=loader_root)
            if not isinstance(cfg_data, dict):
                return cls.unavailable(DictionaryState.CORRUPT, "invalid_localization_config", source_root=loader_root)
            loc_cfg = cfg_data

        if "textureEnabled" in index_data or "texture_enabled" in index_data:
            texture_enabled = bool(index_data.get("textureEnabled", index_data.get("texture_enabled", False)))
        else:
            texture_enabled = bool(loc_cfg.get("replaceTexture", False))

        kv_entries: dict[str, SemanticCandidate] = {}
        master_tables: dict[str, list[SemanticCandidate]] = {}
        format_errs: list[dict[str, Any]] = []
        text_pack_versions: list[tuple[str, str]] = []
        texture_pack_versions: list[tuple[str, str]] = []

        has_active_trans = isinstance(index_data.get("activeTranslation"), dict) and bool(
            str(index_data["activeTranslation"].get("id") or "").strip()
        )
        if not raw_text_packs and not has_active_trans:
            return cls.unavailable(
                DictionaryState.UNAVAILABLE,
                "missing_active_translation",
                source_root=loader_root,
            )

        if not raw_text_packs and isinstance(index_data.get("activeTranslation"), dict):
            act_dir, act_id, act_src, act_err = _resolve_hosted_active_dir(
                index_data["activeTranslation"], sub="local-files"
            )
            if act_err is not None or act_dir is None:
                return cls.unavailable(
                    DictionaryState.CORRUPT,
                    act_err or "missing_active_translation",
                    source_root=loader_root,
                )
            lerr = _load_pack_layers(
                act_dir,
                origin="pack",
                watch=watch,
                kv_entries=kv_entries,
                master_tables=master_tables,
                jp_labels=jp_labels,
                format_errs=format_errs,
            )
            if lerr is not None:
                return cls.unavailable(DictionaryState.CORRUPT, lerr, source_root=loader_root)
            ver_file = act_dir.parent / "version.txt"
            ver = ver_file.read_text(encoding="utf-8", errors="ignore").strip() if ver_file.is_file() else ""
            text_pack_versions.append((f"{act_src}:{act_id}", ver or _sha256_dir(act_dir)[:16]))

        for item in raw_text_packs:
            if isinstance(item, dict):
                rel = str(item.get("path") or item.get("dir") or "")
                ver = str(item.get("version") or "")
            elif isinstance(item, str):
                rel, ver = item, ""
            else:
                return cls.unavailable(DictionaryState.CORRUPT, "invalid_text_pack_entry", source_root=loader_root)
            pack_dir = _safe_resolve(plugin_data, rel)
            if pack_dir is None:
                return cls.unavailable(DictionaryState.CORRUPT, f"path_escape:{rel}", source_root=loader_root)
            lerr = _load_pack_layers(
                pack_dir,
                origin="pack",
                watch=watch,
                kv_entries=kv_entries,
                master_tables=master_tables,
                jp_labels=jp_labels,
                format_errs=format_errs,
            )
            if lerr is not None:
                return cls.unavailable(DictionaryState.CORRUPT, lerr, source_root=loader_root)
            text_pack_versions.append((rel, ver or _sha256_dir(pack_dir)[:16]))

        if not raw_tex_packs and isinstance(index_data.get("activeTexture"), dict):
            tex_dir, tex_id, tex_src, tex_err = _resolve_hosted_active_dir(index_data["activeTexture"], sub="texture2d")
            if tex_err is not None or tex_dir is None:
                texture_pack_versions.append((f"{tex_src}:{tex_id}", "missing"))
            else:
                ver_file = tex_dir / "texture_version.txt"
                ver = ver_file.read_text(encoding="utf-8", errors="ignore").strip() if ver_file.is_file() else ""
                texture_pack_versions.append((f"{tex_src}:{tex_id}", ver or _sha256_dir(tex_dir)[:16]))

        for item in raw_tex_packs:
            if isinstance(item, dict):
                rel = str(item.get("path") or item.get("dir") or "")
                ver = str(item.get("version") or "")
            elif isinstance(item, str):
                rel, ver = item, ""
            else:
                return cls.unavailable(DictionaryState.CORRUPT, "invalid_texture_pack_entry", source_root=loader_root)
            tex_dir = _safe_resolve(plugin_data, rel)
            if tex_dir is None:
                return cls.unavailable(DictionaryState.CORRUPT, f"path_escape:{rel}", source_root=loader_root)
            texture_pack_versions.append((rel, ver or (_sha256_dir(tex_dir)[:16] if tex_dir.is_dir() else "missing")))

        # 用户覆盖层：键值文件逐键覆盖，masterTrans 按文件名整表覆盖（同时支持 Hosted overrides/local-files 与直接覆盖目录）。
        if overrides_dir.is_dir():
            ov_targets = [overrides_dir]
            ov_local = overrides_dir / "local-files"
            if ov_local.is_dir():
                ov_targets.append(ov_local)
            for ov_dir in ov_targets:
                oerr = _load_pack_layers(
                    ov_dir,
                    origin="override",
                    watch=watch,
                    kv_entries=kv_entries,
                    master_tables=master_tables,
                    jp_labels=jp_labels,
                    format_errs=format_errs,
                )
                if oerr is not None:
                    return cls.unavailable(DictionaryState.CORRUPT, oerr, source_root=loader_root)

        font_path, font_digest = _resolve_font_info(index_data, plugin_data, overrides_dir)
        epoch = ResourceEpoch(
            session_id=session_id,
            index_digest=_sha256_file(index_path),
            text_pack_versions=tuple(text_pack_versions),
            texture_pack_versions=tuple(texture_pack_versions),
            texture_enabled=texture_enabled,
            font_path=font_path,
            font_digest=font_digest,
            overrides_digest=_sha256_dir(overrides_dir),
            locale=str(index_data.get("locale") or "zh-CN"),
        )

        entries = list(kv_entries.values())
        for rows in master_tables.values():
            entries.extend(rows)

        result = cls(
            state=DictionaryState.READY,
            epoch=epoch,
            entries=entries,
            format_errors=format_errs,
            source_root=loader_root,
        )

        if font_path:
            watch[Path(font_path)] = _signature(Path(font_path))
        result._watch = watch
        return result

    @classmethod
    def load_legacy_probe(
        cls,
        local_root: Path,
        *,
        session_id: str = "legacy-probe",
        jp_labels: Mapping[str, str] | None = None,
    ) -> LocalifyDictionary:
        """仅用于离线覆盖率与冲突审计的只读旧版探针（不可作为运行时 Hosted 索引）。"""
        local_root = Path(local_root)
        pack_dir = local_root / "local-files" if (local_root / "local-files").is_dir() else local_root
        if not pack_dir.is_dir():
            return cls.unavailable(
                DictionaryState.UNAVAILABLE,
                "missing_legacy_local_files",
                source_root=pack_dir,
                is_legacy_probe=True,
            )

        kv_entries: dict[str, SemanticCandidate] = {}
        master_tables: dict[str, list[SemanticCandidate]] = {}
        format_errs: list[dict[str, Any]] = []
        lerr = _load_pack_layers(
            pack_dir,
            origin="pack",
            kv_entries=kv_entries,
            master_tables=master_tables,
            jp_labels=jp_labels,
            format_errs=format_errs,
        )
        if lerr is not None:
            return cls.unavailable(
                DictionaryState.CORRUPT,
                lerr,
                source_root=pack_dir,
                is_legacy_probe=True,
            )

        epoch = ResourceEpoch(
            session_id=session_id,
            index_digest="legacy-probe",
            text_pack_versions=(("local-files", _sha256_dir(pack_dir)[:16]),),
            texture_pack_versions=(),
            texture_enabled=(local_root / "texture2d").is_dir(),
            font_path=None,
            font_digest=None,
            overrides_digest="none",
            locale="zh-CN",
        )
        entries = list(kv_entries.values())
        for rows in master_tables.values():
            entries.extend(rows)

        return cls(
            state=DictionaryState.READY,
            epoch=epoch,
            entries=entries,
            format_errors=format_errs,
            is_legacy_probe=True,
            source_root=pack_dir,
        )

    def lookup_key(self, key: str) -> SemanticCandidate | None:
        return self._by_key.get(key)

    def conflicts(self) -> dict[str, list[SemanticCandidate]]:
        """返回规整显示文本对应多个不同 key 的冲突表。"""
        out: dict[str, list[SemanticCandidate]] = {}
        for norm_text, cands in self._by_norm.items():
            distinct_keys = {c.key for c in cands}
            if len(distinct_keys) > 1:
                out[norm_text] = list(cands)
        return out

    def match(
        self,
        raw_text: str,
        *,
        context: SemanticContext | None = None,
        source: str = "ocr",
        rect: tuple[int, int, int, int] = (0, 0, 0, 0),
        conf: float = 1.0,
        frame_seq: int | None = None,
        field_scope: str = "general",
        resource_key: str | None = None,
        master_id_hint: str | None = None,
        upgrade_hint: int | None = None,
    ) -> LocalizedTextHit:
        """按上下文消歧匹配单条文字。只有 UNIQUE 才填充 matched / jp_label / master_id。"""
        norm, variants_used = normalize_display_text(raw_text, field_scope=field_scope)

        def _hit(
            status: MatchStatus,
            matched: SemanticCandidate | None,
            candidates: tuple[SemanticCandidate, ...],
        ) -> LocalizedTextHit:
            jp_label: str | None = None
            master_id: str | None = None
            if status is MatchStatus.UNIQUE and matched is not None:
                jp_label = matched.jp_text
                master_id = matched.master_id
            return LocalizedTextHit(
                raw_text=raw_text,
                normalized_text=norm,
                source=source,
                rect=rect,
                conf=conf,
                frame_seq=frame_seq,
                status=status,
                matched=matched if status is MatchStatus.UNIQUE else None,
                candidates=candidates,
                jp_label=jp_label,
                master_id=master_id,
                variants_used=variants_used,
            )

        if not self.is_ready or not norm:
            return _hit(MatchStatus.UNKNOWN, None, ())

        # 剧情文本绝不能被解释成按钮 / 动作语义
        if _is_story_context(context):
            return _hit(MatchStatus.UNKNOWN, None, ())

        # 截断名称不猜
        if any(m in norm for m in _TRUNCATION_MARKERS):
            return _hit(MatchStatus.UNKNOWN, None, ())

        # 资源键直查（如本地快照已提供键）
        if resource_key is not None:
            cand = self._by_key.get(resource_key)
            if cand is None:
                return _hit(MatchStatus.UNKNOWN, None, ())
            rule = CONTEXT_RULES.get(cand.key)
            if rule is not None and not rule.matches(context):
                return _hit(MatchStatus.AMBIGUOUS, None, (cand,))
            return _hit(MatchStatus.UNIQUE, cand, (cand,))

        cands = self._by_norm.get(norm)
        if not cands:
            return _hit(MatchStatus.UNKNOWN, None, ())

        # 实体交叉核验（卡 / 饮料 / 道具 / 偶像）：若存在多卡或强化等级提示，按提示过滤；提示零命中返回 UNKNOWN（绝不忽略提示）
        filtered = cands
        if master_id_hint is not None:
            by_mid = tuple(c for c in filtered if c.master_id == master_id_hint)
            if not by_mid:
                return _hit(MatchStatus.UNKNOWN, None, ())
            filtered = by_mid
        if upgrade_hint is not None:
            by_up = tuple(c for c in filtered if c.upgrade_count == upgrade_hint)
            if not by_up:
                return _hit(MatchStatus.UNKNOWN, None, ())
            filtered = by_up

        # 单候选：若该键受上下文规则约束，仍必须满足上下文才算 UNIQUE（防止误判「结束」/ 模态外「取消」）
        if len(filtered) == 1:
            only = filtered[0]
            rule = CONTEXT_RULES.get(only.key)
            if rule is not None and not rule.matches(context):
                return _hit(MatchStatus.AMBIGUOUS, None, filtered)
            return _hit(MatchStatus.UNIQUE, only, filtered)

        # 多候选：按上下文规则筛选（绝不按相似度第一名或随意顺序归一）
        if context is not None:
            ctx_hits = tuple(
                c for c in filtered if (rule := CONTEXT_RULES.get(c.key)) is not None and rule.matches(context)
            )
            if len(ctx_hits) == 1:
                return _hit(MatchStatus.UNIQUE, ctx_hits[0], ctx_hits)
            if len(ctx_hits) > 1:
                return _hit(MatchStatus.AMBIGUOUS, None, ctx_hits)

        return _hit(MatchStatus.AMBIGUOUS, None, filtered)
