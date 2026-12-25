"""审查日程（平台读面板，exam.turn_types）和局面 / 搜索回合属性表的对齐规则（局面路径 bench_bridge.advisor._fix_obs 和
搜索路径 search.exam_algo.ExamGnrpa._align 共用）。

日程按实际回合编号存（下标 0 = 第 1 回合，hiro.vision.schedule.turn_types）：开考第 1 回合探测时长度 = 总回合数；
续跑后在第 N 回合探测时，探测拿「剩余回合数」当总回合数截断，长度只有剩余回合数（读不到的前面几回合是 None）。
局面表（UIObs exam.types）的编号看来源：编成 / 主数据给了总回合数且画面有剩余回合时，turn = 总数 − 剩余 + 1，是实际编号；
否则 turn 用本场计数（续跑没恢复考试记忆就从 1 数起），和日程的编号错开，只有长度一样时才当作对齐（原有行为）。
"""

from __future__ import annotations


def align_known_types(known, table_len: int, *, actual: bool = False) -> list | None:
    """日程 known 能和长度 table_len 的回合表按下标对齐时，返回补齐到 table_len 的日程（没有的回合是 None，不覆盖）；对不齐返回 None。

    - 长度一致：按下标对齐（正常从第 1 回合开始的路径，和原来一样）；
    - 日程比回合表短，且回合表是实际回合编号（actual=True）：日程是同一编号下的前缀（探测按剩余回合数截断），后面补 None；
    - 其余（日程更长、或回合表编号不确定）：对不齐，不覆盖——套错回合比不套危险。"""
    if not known or table_len <= 0:
        return None
    n = len(known)
    if n == table_len:
        return list(known)
    if actual and n < table_len:
        return list(known) + [None] * (table_len - n)
    return None
