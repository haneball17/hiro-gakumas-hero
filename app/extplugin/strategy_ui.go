package extplugin

// 决策点开关的界面（设计稿第 7 节）：插件 tab 详情「权限与接管」和已安装卡上各画一份。

import (
	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// toggleConfirm 是「现在由 X 接管，打开会换成 Y」等用户点
type toggleConfirm struct {
	id, owner string
	dp        DecisionPoint
}

// decisionToggles 画插件 man 能接管的每个决策点一个开关。插件没启用、正在打局、strategy.json 读不出来时禁用并写原因。
func (m *Manager) decisionToggles(c *ui.Context, h plugin.Host, man *Manifest, live bool) {
	dps := DecisionPoints(man)
	if len(dps) == 0 {
		return
	}
	id := man.ID
	m.mu.Lock()
	enabled := m.exts[id] != nil
	m.mu.Unlock()
	d, _, err := m.readStrategy()
	kit.Section(c, "接管")
	switch {
	case err != nil:
		ui.Text(c, err.Error()).FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
	case !enabled:
		kit.Note(c, "同意并启用后才能打开接管。")
	case live:
		kit.Note(c, "正在打局，打完再改。")
	}
	off := err != nil || !enabled || live
	for _, dp := range dps {
		owner := ownerIn(d, dp)
		on := owner == id
		if dp.Kind == "observation_source" {
			on = d != nil && containsString(stringList(d["sources"]), id)
		}
		val := on
		c.Key("dp-" + id + "-" + dp.Kind + "-" + dp.Mode + "-" + dp.Page)
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
			ui.Checkbox(c, &val, dp.Label()).Disabled(off)
			if other := otherOwner(d, dp, id); !on && other != "" {
				ui.Text(c, "现由「"+other+"」接管").FontSize(kit.FTag).TextColor(kit.Ink3)
			}
			if d != nil && idolOverrideIn(d, dp) {
				ui.Text(c, "部分偶像另有设置").FontSize(kit.FTag).TextColor(kit.Ink3)
			}
		})
		if val == on || off {
			continue
		}
		if other := otherOwner(d, dp, id); val && other != "" {
			m.tab.confirm = &toggleConfirm{id: id, owner: other, dp: dp}
			continue
		}
		if err := m.SetDecisionPoint(id, dp.Kind, dp.Mode, dp.Page, val); err != nil {
			m.setNote(err.Error(), true)
		}
	}
	if q := m.tab.confirm; q != nil && q.id == id {
		ui.Column(c).Key("dp-confirm-" + id).Gap(kit.S2).Padding(kit.S3).Radius(kit.R8).Background(kit.Surface2).Children(func() {
			ui.Text(c, "现在由「"+q.owner+"」接管「"+q.dp.Label()+"」，打开会换成「"+man.Name+"」。").
				FontSize(kit.FNote).TextColor(kit.WarnInk).Wrap()
			ui.Row(c).Gap(kit.S3).Children(func() {
				if kit.Secondary(c, "换成「"+man.Name+"」").Key("dp-confirm-yes-" + id).Disabled(off).Clicked() {
					m.tab.confirm = nil
					if err := m.SetDecisionPoint(id, q.dp.Kind, q.dp.Mode, q.dp.Page, true); err != nil {
						m.setNote(err.Error(), true)
					}
				}
				if kit.Ghost(c.Key("dp-confirm-no-"+id), "不换").Clicked() {
					m.tab.confirm = nil
				}
			})
		})
	}
}

func containsString(xs []string, s string) bool {
	for _, x := range xs {
		if x == s {
			return true
		}
	}
	return false
}

// engineOverrides 是 strategy.json 里明确给考试出牌配了别的插件的模式（内置引擎卡上写「这几个模式被盖掉」）。
func (m *Manager) engineOverrides() []string {
	d, _, err := m.readStrategy()
	if err != nil {
		return nil
	}
	var out []string
	for _, md := range pluginRules.Modes {
		if s := pluginOwner(effectiveExam(d, md)); s != "" && s != EngineID { // 含全局 exam 回退
			out = append(out, labelOr(modeLabel, md)+" 由「"+s+"」接管")
		}
	}
	return out
}
