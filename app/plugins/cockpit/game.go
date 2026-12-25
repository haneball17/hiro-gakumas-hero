package cockpit

import (
	"fmt"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// N126：一局培育停了再续打会拆成几个任务（CLI run status 给 game / segments / segment）。

// gameSegments 是这个任务所在那一局按顺序的几段；只有一段、或旧 CLI 没给时为 nil。
func gameSegments(v *plugin.JobView) []string {
	if v == nil || v.Job == nil || len(v.Job.Segments) < 2 {
		return nil
	}
	return v.Job.Segments
}

// gameScores 是整局成绩：从最后一段往前找第一段有成绩的（每段结束时的成绩都从这一局第一段算起），连同那一段的编号。
func gameScores(h plugin.Host, segs []string) (string, *plugin.JobView) {
	for i := len(segs) - 1; i >= 0; i-- {
		if v := h.Job(segs[i]); v != nil && len(v.Report()) > 0 {
			return segs[i], v
		}
	}
	return "", nil
}

// segmentWhy 是一段停下的原因（白话）。出错原因用 CLI 给的（已经过 reason_text 改成白话，#627）。
func segmentWhy(v *plugin.JobView) string {
	if v == nil || v.State == "" {
		return "正在读取…"
	}
	switch v.State {
	case "failed":
		if why := cleanReason(v.FailReason()); why != "" {
			return why
		}
		return "出错停下了，没留下原因"
	case "lost":
		return "初星助手关掉或重启时这一段还在跑，没做完"
	case "stopped":
		return "手动停下"
	case "done":
		return "打完了"
	}
	if st := labels.State(v.DisplayState()); st != "" {
		return st
	}
	return "正在打"
}

// gameBlock：标题「这一局分了 N 段」；先给整局成绩和复盘入口，再一段一行（第几段、停下的原因），点一段打开它的任务页。
func (s *state) gameBlock(c *ui.Context, h plugin.Host, id string, segs []string) {
	// 自成一张卡、标题用正文字号加粗：这一节说的是整局，和下面只属于这一段的结果、用时分开
	ui.Column(c).Gap(kit.S4).Padding(kit.S4, kit.S5).Radius(kit.R12).Border(kit.Hair, kit.Line).Children(func() {
		ui.Text(c, fmt.Sprintf("这一局分了 %d 段", len(segs))).FontSize(kit.FBody).FontWeight(700).TextColor(kit.Ink)
		if last, lv := gameScores(h, segs); lv != nil {
			ui.Column(c).Gap(kit.S3).Children(func() {
				ui.Text(c, "整局成绩").FontSize(kit.FTag).TextColor(kit.Ink3)
				scoreStrip(c, lv.Report())
				if note := lv.ReportHiddenNote(); note != "" { // 用了种子还原等隐藏信息：战绩单独统计
					kit.Note(c, note)
				}
				ui.Column(c).AlignItems(ui.Start).Gap(kit.S1).Children(func() { s.reviewButton(c, h, last) }) // 复盘按整局生成（run review 从这一局第一段读起）
			})
		}
		ui.Column(c).Gap(kit.S1).Children(func() {
			for i, sid := range segs {
				name := fmt.Sprintf("第 %d 段", i+1)
				shown := name
				if sid == id {
					shown += "（正在看）"
				}
				why := segmentWhy(h.Job(sid))
				col := kit.Ink2
				if sv := h.Job(sid); sv != nil && (sv.State == "failed" || sv.State == "lost") {
					col = kit.BadInk
				}
				if kit.RowButton(c, "seg-"+sid, name, sid == id).Padding(kit.S2, kit.S3).Children(func() {
					ui.Column(c).Gap(kit.S0).Shrink(1).Children(func() {
						ui.Text(c, shown).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
						ui.Text(c, why).FontSize(kit.FNote).TextColor(kit.InkOf(col)).Wrap()
					})
				}).Clicked() && sid != id {
					h.OpenPanel("cockpit", "job:"+sid)
				}
			}
		})
	})
}
