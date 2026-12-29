package start

import (
	"fmt"
	"strconv"
	"strings"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/common"
)

// 支援卡升级问卡（N278 PR 4）：开局检查发现编成方案里有自有支援卡没升到能升的等级（level_now < level_reach），
// CLI 报 support_upgrade_ask、带上要升级的卡和重发参数，宿主做成这张卡（shell.AskCard）。
// 「升级」「不升级」按原来的开局参数加 --support-upgrade yes / no 直接重新发起开局（不经过 agent），之后照常出开局确认卡；
// 「取消」只关掉卡。这张卡不是待确认，权限档管不到它：「全自动」也停下等玩家点（由玩家决定）。

// upgradeAskTitle 是问卡标题（用户原话）。
const upgradeAskTitle = "发现了更好的支援卡，是否将支援卡升级？"

// upgradeNoText 是玩家选了「不升级」后开局确认卡上的那一行（CLI 已经写进「开局前」时不再重复）。
const upgradeNoText = "没有升级支援卡：按现在的等级重排了方案"

// upgradeUnsupportedText 是这台设备还不能自动升级时问卡上的那句（CLI 没给 upgrade_reason 时用；N278 PR 6）。
const upgradeUnsupportedText = "这台设备还不能自动升级支援卡，请到游戏里手动升级后重扫支援卡，并在「编成方案」页重新生成方案，或选「不升级」"

// upgradeSupported 是这台设备能不能在开局前自动升级：CLI 给了 upgrade_supported=false 才算不能（旧 CLI 没这个键 = 能）。
func upgradeSupported(card plugin.Card) (bool, string) {
	if v, ok := card["upgrade_supported"].(bool); !ok || v {
		return true, ""
	}
	if why, _ := card["upgrade_reason"].(string); strings.TrimSpace(why) != "" {
		return false, why
	}
	return false, upgradeUnsupportedText
}

type upgradeItem struct {
	id, name      string
	now, target   int
	pt            int
	ptKnown, okLv bool
}

func numOf(v any) (int, bool) {
	switch x := v.(type) {
	case float64:
		return int(x), true
	case int:
		return x, true
	case int64:
		return int(x), true
	}
	return 0, false
}

func upgradeItemsOf(v any) []upgradeItem {
	raw, _ := v.([]any)
	var out []upgradeItem
	for _, x := range raw {
		m, _ := x.(map[string]any)
		if m == nil {
			continue
		}
		it := upgradeItem{}
		it.id, _ = m["support_card_id"].(string)
		it.name, _ = m["name"].(string)
		now, ok1 := numOf(m["level_now"])
		target, ok2 := numOf(m["level_target"])
		it.now, it.target, it.okLv = now, target, ok1 && ok2
		it.pt, it.ptKnown = numOf(m["pt"])
		out = append(out, it)
	}
	return out
}

// strArgs 是卡里存的重发参数（刚做出来是 []any，测试里也可能是 []string）。
func strArgs(v any) []string {
	switch x := v.(type) {
	case []string:
		return x
	case []any:
		var out []string
		for _, s := range x {
			if str, ok := s.(string); ok {
				out = append(out, str)
			}
		}
		return out
	}
	return nil
}

// thousands 是带千分位的整数（207,700）。
func thousands(n int) string {
	s := strconv.Itoa(n)
	neg := strings.HasPrefix(s, "-")
	s = strings.TrimPrefix(s, "-")
	var b strings.Builder
	for i, r := range s {
		if i > 0 && (len(s)-i)%3 == 0 {
			b.WriteByte(',')
		}
		b.WriteRune(r)
	}
	if neg {
		return "-" + b.String()
	}
	return b.String()
}

// detail 是一张卡名字下面那句「Lv1 → Lv60 · 约 207,700 Pt」（查不到消耗写「Pt 未知」）。
func (it upgradeItem) detail() string {
	lv := "等级未知"
	if it.okLv {
		lv = fmt.Sprintf("Lv%d → Lv%d", it.now, it.target)
	}
	if !it.ptKnown {
		return lv + " · Pt 未知"
	}
	return lv + " · 约 " + thousands(it.pt) + " Pt"
}

// upgradeTotal 是合计那一行：CLI 给了合计就用；有卡查不到消耗时合计是 null，写明几张查不到（不写一个偏小的数）。
func upgradeTotal(card plugin.Card, items []upgradeItem) string {
	if n, ok := numOf(card["pt_total"]); ok {
		return "约 " + thousands(n) + " Pt"
	}
	unknown := 0
	for _, it := range items {
		if !it.ptKnown {
			unknown++
		}
	}
	if unknown > 0 {
		return fmt.Sprintf("Pt 未知（%d 张卡查不到消耗）", unknown)
	}
	return "Pt 未知"
}

// supportUpgradeCard 画问卡。卡的样子跟开局确认卡一套（橙描边、渐变卡头、键值行、卡脚按钮）；在页面弹框里（inModal）不再描边、加阴影。
func supportUpgradeCard(c *ui.Context, h plugin.Host, cat *common.Catalog, card plugin.Card) {
	status, _ := card["status"].(string)
	picked, _ := card["picked"].(string)
	waiting := status == "waiting"
	busy := waiting && h.Busy() // 助手还在回复：这时不让点（同选择卡，library.go）
	inModal, _ := card["inModal"].(bool)
	items := upgradeItemsOf(card["items"])
	args := strArgs(card["args"])
	canUpgrade, whyNot := upgradeSupported(card)

	frame := ui.Column(c).MaxWidth(560).Radius(kit.R20).Background(kit.CardBg).Clip()
	switch {
	case inModal:
		frame = frame.Radius(kit.R16).Background(ui.Transparent)
	case waiting:
		frame = frame.Border(1, kit.Warn).Shadow(0, 8, 28, 0, kit.ShadowWarm)
	default: // 选过 / 取消了：不再用待确认的橙框抢眼
		frame = frame.Border(kit.Hair, kit.Line)
	}
	frame.Children(func() {
		ui.Row(c).Gap(kit.S4).Padding(kit.S5).AlignItems(ui.Center).Gradient(kit.ConfirmHeadFrom, kit.ConfirmHeadTo, 90).Children(func() {
			ui.Column(c).Size(48, 48).Radius(kit.R12).Background(kit.CardBg).Center().Shrink(0).Children(func() {
				ui.Icon(c, kit.IcArrowUp).FontSize(kit.IconL).TextColor(kit.BrandInk)
			})
			ui.Column(c).Gap(kit.S1).Shrink(1).Children(func() {
				ui.Text(c, upgradeAskTitle).FontSize(kit.FHead).FontWeight(700).TextColor(kit.Ink).Wrap()
				ui.Text(c, fmt.Sprintf("编成方案里有 %d 张支援卡还没升到能升的等级", len(items))).FontSize(kit.FSmall).TextColor(kit.Ink2).Wrap()
				ui.Row(c).Gap(kit.S2).Padding(kit.S1, 0, 0, 0).AlignItems(ui.Center).Children(func() {
					tag, fg, bg := "待选择", kit.WarnInk, kit.WarnT
					switch {
					case status == "picked" && picked == "yes":
						tag, fg, bg = "已选择升级", kit.Ink2, kit.Surface2
					case status == "picked":
						tag, fg, bg = "已选择不升级", kit.Ink2, kit.Surface2
					case status == "cancelled":
						tag, fg, bg = "已取消", kit.Ink2, kit.Surface2
					}
					ui.Text(c, tag).FontSize(kit.FLabel).FontWeight(600).TextColor(kit.InkOf(fg)).Padding(kit.S0, kit.S3).Radius(99).Background(bg)
				})
			})
		})
		ui.Column(c).Gap(kit.S3).Padding(kit.S4).Children(func() {
			for i, it := range items {
				zh := ""
				if it.id != "" {
					if en := cat.Get(h, it.id); en != nil {
						zh = en.Name
					}
				}
				name := common.Both(zh, it.name)
				if name == "" {
					name = "支援卡" // 名字还没查到：不露编号
				}
				ui.Row(c).Key(fmt.Sprintf("up-item-%d", i)).Gap(kit.S3).AlignItems(ui.Center).Tooltip(common.Tip(cat.Get(h, it.id), name, it.detail())).Children(func() {
					sprite := ""
					if it.id != "" {
						sprite = cat.Sprite(h, "support-"+it.id)
					}
					kit.Thumb(c, sprite, 34, 34, 7)
					ui.Column(c).Gap(kit.S0).Shrink(1).Children(func() {
						ui.Text(c, name).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).MaxLines(1).Ellipsis("…")
						ui.Text(c, it.detail()).FontSize(kit.FNote).TextColor(kit.Ink2)
					})
				})
			}
			kit.KV(c, "合计", upgradeTotal(card, items))
			have := "开局前在游戏里读"
			if n, ok := numOf(card["pt_have"]); ok {
				have = thousands(n) + " Pt"
			}
			kit.KV(c, "持有 Pt", have)
			kit.Note(c, "升级只花支援卡强化 Pt，不用重复卡；不升级会按现在的等级重排编成方案。")
			if !canUpgrade && waiting {
				ui.Text(c, whyNot).FontSize(kit.FSmall).TextColor(kit.WarnInk).Wrap()
			}
			switch {
			case busy:
				kit.Note(c, "请等待当前回复完成。")
			case status == "picked" && picked == "yes":
				kit.Note(c, "已选择升级：开局确认卡上会写明开局前升级哪几张。")
			case status == "picked":
				kit.Note(c, "已选择不升级：按现在的等级重排编成方案后开局。")
			case status == "cancelled":
				kit.Note(c, "已取消，没有开局。")
			}
			ui.Box(c).Height(kit.S1)
			off := !waiting || busy || len(args) == 0
			pick := func(v, label string) {
				card["status"], card["picked"] = "picked", v
				h.RunArgs(label, append(append([]string{"run", "start"}, args...), "--support-upgrade", v))
			}
			ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Wrap().Children(func() {
				ui.Spacer(c)
				if kit.Secondary(c, "取消").Key("upgrade-cancel").Label("取消").Disabled(!waiting || busy).Clicked() && waiting && !busy {
					card["status"] = "cancelled"
				}
				// 这台设备还不能自动升级：能点的只有「不升级」，它当主按钮；「升级」降成灰的次要按钮（PR 6 review）
				var no ui.Element
				if waiting && !canUpgrade {
					no = kit.PrimaryOff(c, "不升级", off)
				} else {
					no = kit.Secondary(c, "不升级").Disabled(off)
				}
				if no.Key("upgrade-no").Label("不升级").Clicked() && !off {
					pick("no", "不升级支援卡，按现在的等级开局")
				}
				var yes ui.Element
				yesOff := off || !canUpgrade // 这台设备还不能自动升级：「升级」点不了，原因写在上面
				if waiting && canUpgrade {
					yes = kit.PrimaryOff(c, "升级", yesOff)
				} else { // 选过 / 取消了，或这台设备升不了：灰的次要按钮，不能看着像是选了它 / 该点它
					yes = kit.Secondary(c, "升级").Disabled(true)
				}
				if yes.Key("upgrade-yes").Label("升级").Clicked() && !yesOff {
					pick("yes", "升级支援卡后开局")
				}
			})
		})
	})
}
