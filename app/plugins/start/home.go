package start

// 首页「开始培育」「领日常奖励」先选再开（用户 11-30：点了零确认直接开、不明确；要像 MAA 那样自己勾做什么）。
// 设计 docs/ryugi/specs/2026-11-30-home-start-daily-design.md。两个弹窗画在插件的 Overlay 里（页面、对话两种界面都有）；
// 「开始」以后照常走 h.RunArgs，权限档要确认的还会出宿主的确认框，插件自己不能确认任务。

import (
	"fmt"
	"strings"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/common"
)

// dailyTask 是日常的一项（hiro run start daily --items 认的名字）。
type dailyTask struct{ id, name, desc string }

var dailyTasks = []dailyTask{
	{"activity_funds", "活动费", "领取活动费"},
	{"presents", "礼物", "一键领取礼物箱"},
	{"assignment", "工作派遣", "领回报酬并重新派遣"},
	{"contest", "竞赛", "打完当天 5 场"},
	{"shop", "商店", "金币商店、体力商店（只用金币和 AP）"},
	{"coin_gacha", "硬币扭蛋", "用各池的硬币抽"},
	{"mission_reward", "任务奖励", "领取任务奖励"},
	{"club_reward", "社团", "领取社团奖励"},
}

// taskOn 是这一项勾没勾：硬币扭蛋看扭蛋的选项（不抽 = 不勾），其余看 skip。
func (s *state) taskOn(id string) bool {
	if id == "coin_gacha" {
		return s.gachaMode != 0
	}
	return !s.skip[id]
}

func (s *state) setTask(id string, on bool) {
	if id == "coin_gacha" {
		switch {
		case on && s.gachaMode == 0:
			s.gachaMode = 1 // 勾上：缺省自动抽 1 次
		case !on:
			s.gachaMode = 0
		}
		return
	}
	if s.skip == nil {
		s.skip = map[string]bool{}
	}
	if on {
		delete(s.skip, id)
		if id == "shop" && !s.shopBuys() {
			s.shopMode = 1 // 勾上商店却什么都不买等于空跑：缺省买推荐（只花金币）
		}
	} else {
		s.skip[id] = true
	}
}

// shopBuys：商店有没有要买的（金币商店推荐 / 全部，或勾了体力商店的某项）。什么都不买时商店这一项等于空跑。
func (s *state) shopBuys() bool {
	if s.shopMode != 0 {
		return true
	}
	for _, on := range s.shopAP {
		if on {
			return true
		}
	}
	return false
}

// gachaPulls：扭蛋真的会抽（自动 1 次，或自定义里至少一个池填了次数）。
func (s *state) gachaPulls() bool {
	if s.gachaMode == 1 {
		return true
	}
	if s.gachaMode != 2 {
		return false
	}
	for _, n := range s.gachaN {
		v := 0
		if _, err := fmt.Sscanf(strings.TrimSpace(n), "%d", &v); err == nil && v > 0 {
			return true
		}
	}
	return false
}

// taskDoes 是这一项真的会做事：勾上了，而且商店有要买的、扭蛋有要抽的（#248 复审：原来空跑的也算进「已选」）。
func (s *state) taskDoes(id string) bool {
	switch id {
	case "shop":
		return s.taskOn(id) && s.shopBuys()
	case "coin_gacha":
		return s.gachaPulls()
	}
	return s.taskOn(id)
}

// dailyChosen 是真的会做的几项（按清单顺序）：数项数、拼 --items、能不能开始都看它。
func (s *state) dailyChosen() []dailyTask {
	var out []dailyTask
	for _, t := range dailyTasks {
		if s.taskDoes(t.id) {
			out = append(out, t)
		}
	}
	return out
}

// needItems：要不要传 --items。只有真的少做了什么时才传——不勾的是那六项之一，或者商店有要买的却没勾；
// 商店没东西买、扭蛋不抽时照旧不传（后端照常跑空，和原来一样），缺省的命令和确认摘要不变。
func (s *state) needItems() bool {
	for _, t := range dailyTasks {
		switch t.id {
		case "coin_gacha":
			continue
		case "shop":
			if !s.taskOn(t.id) && s.shopBuys() {
				return true
			}
		default:
			if !s.taskOn(t.id) {
				return true
			}
		}
	}
	return false
}

// dailySpend 是会花什么的一句话（弹窗底部）：「会花金币（推荐商品）、AP（2 项）、硬币（自动 1 次）」或「不花钱」。
func (s *state) dailySpend() string {
	var parts []string
	if s.taskDoes("shop") {
		if s.shopMode != 0 {
			parts = append(parts, "金币（"+[]string{"", "推荐商品", "全部商品"}[s.shopMode]+"）")
		}
		n := 0
		for _, on := range s.shopAP {
			if on {
				n++
			}
		}
		if n > 0 {
			parts = append(parts, fmt.Sprintf("AP（%d 项）", n))
		}
	}
	if s.taskDoes("coin_gacha") {
		parts = append(parts, "硬币（"+map[bool]string{true: "自动 1 次", false: "自定义次数"}[s.gachaMode == 1]+"）")
	}
	if len(parts) == 0 {
		return "不花钱"
	}
	return "会花" + strings.Join(parts, "、") + "，不花钻石"
}

// dailyBrief 是首页卡上那句「已选 6 项：活动费、礼物、竞赛…」。
func (s *state) dailyBrief(h plugin.Host) string {
	s.dailyLoad(h)
	ch := s.dailyChosen()
	if len(ch) == 0 {
		return "还没选要做的项目"
	}
	names := make([]string, len(ch))
	for i, t := range ch {
		names[i] = t.name
	}
	return fmt.Sprintf("已选 %d 项：%s", len(ch), strings.Join(names, "、"))
}

// dailyChecklist 是 MAA 式的日常清单：每项一行勾选，竞赛 / 商店 / 扭蛋的选项跟在那一项下面（勾上才显示）。
// 首页弹窗和「日常」页共用；选了什么记在 daily-prefs.json。
func (s *state) dailyChecklist(c *ui.Context, h plugin.Host) {
	s.dailyLoad(h)
	defer s.dailySave()
	if s.dailyErr != "" {
		ui.Text(c, "日常选项保存失败："+s.dailyErr+"。将自动重试，未保存前重开会恢复上次设置。").FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
	}
	ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
		ui.Text(c, fmt.Sprintf("已选 %d / %d 项", len(s.dailyChosen()), len(dailyTasks))).FontSize(kit.FNote).TextColor(kit.Ink3)
		ui.Spacer(c)
		if kit.Ghost(c.Key("daily-all"), "全选").Tooltip("要花金币 / 硬币的商店和扭蛋不动，按你设好的来").Clicked() {
			for _, t := range dailyTasks {
				if t.id != "shop" && t.id != "coin_gacha" {
					s.setTask(t.id, true)
				}
			}
		}
		if kit.Ghost(c.Key("daily-none"), "全不选").Clicked() {
			for _, t := range dailyTasks {
				s.setTask(t.id, false)
			}
		}
	})
	ui.Column(c).Radius(kit.R12).Border(kit.Hair, kit.Line).Background(kit.CardBg).Clip().Dividers(kit.Hair, kit.Line).Children(func() {
		for _, t := range dailyTasks {
			s.taskRow(c, t)
		}
	})
}

func (s *state) taskRow(c *ui.Context, t dailyTask) {
	on := s.taskOn(t.id)
	// 整行都能点（勾选框、名字、说明），说明写在名字下面；没有子选项的行不占多余高度（11-30 critique：行高不齐、只有框能点）
	ui.Column(c).Key("task-"+t.id).Gap(kit.S2).Padding(kit.S2, kit.S3).Children(func() {
		v := on
		row := ui.CheckboxBase(c, &v).Label(t.name).Gap(kit.S4).AlignItems(ui.Center).Padding(kit.S2).Radius(kit.R8)
		if row.Hovered() {
			row = row.Background(kit.Surface2)
		}
		row.Children(func() {
			box := ui.Column(c).Size(18, 18).Radius(5).Center().Shrink(0).Border(1.5, kit.LineStr).Background(kit.CardBg)
			if v {
				box = box.Border(1.5, kit.Primary_).Background(kit.Primary_)
			}
			box.Children(func() {
				if v {
					ui.Icon(c, kit.IcCheck).FontSize(kit.IconS).TextColor(kit.OnPrim)
				}
			})
			ui.Column(c).Gap(kit.S0).Grow(1).Shrink(1).Children(func() {
				ui.Text(c, t.name).FontSize(kit.FBody).FontWeight(600).TextColor(kit.Ink)
				ui.Text(c, t.desc).FontSize(kit.FNote).TextColor(kit.Ink2).MaxLines(1).Ellipsis("…")
			})
		})
		if v != on {
			s.setTask(t.id, v)
			on = v
		}
		if !on || (t.id != "contest" && t.id != "shop" && t.id != "coin_gacha") {
			return
		}
		ui.Column(c).Gap(kit.S3).Padding(0, 0, kit.S0, 18+kit.S4+kit.S2).Children(func() { // 和名字对齐：框 18 + 间距 12 + 行内边距 6
			switch t.id {
			case "contest":
				ui.Segmented(c, &s.contestPick, "综合力最低", "第 1 位", "第 2 位", "第 3 位")
			case "shop":
				s.shopOptions(c)
				if !s.shopBuys() {
					ui.Text(c, "还没选要买什么，这一项不会做：选金币商店的买法或勾体力商店").FontSize(kit.FNote).TextColor(kit.WarnInk).Wrap()
				}
			case "coin_gacha":
				s.gachaOptions(c)
				if !s.gachaPulls() {
					ui.Text(c, "还没填要抽几次，这一项不会做").FontSize(kit.FNote).TextColor(kit.WarnInk).Wrap()
				}
			}
		})
	})
}

// shopOptions 是「商店」勾上以后的选项：金币商店买不买、额外买什么、免费刷新、体力商店。
func (s *state) shopOptions(c *ui.Context) {
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
		ui.Text(c, "金币商店").FontSize(kit.FNote).TextColor(kit.Ink2).Width(56).Shrink(0)
		ui.Row(c).Key("shop-mode").Children(func() {
			ui.Segmented(c, &s.shopMode, "不买", "推荐", "全部")
		}).Tooltip("仅消耗金币，绝不消耗钻石。若当日未购买且无推荐商品，则自动买最便宜的 1 件以完成日常任务。")
	})
	if s.shopMode != 0 { // 「额外购买」是推荐 / 全部的补充，不买时不显示也不传（#122 review）
		ui.Row(c).Key("shop-items").Children(func() {
			ui.TextInput(c, &s.shopItems).Grow(1).Placeholder("额外购买（可选）：商品名，逗号分隔，如 仓本千奈的碎片,再挑战券").FontSize(kit.FSmall)
		})
		ui.Row(c).Key("shop-refresh").Children(func() {
			ui.Checkbox(c, &s.shopRefresh, "使用每日免费刷新")
		}).Tooltip("仅在右上角显示「リスト更新:1回無料」时触发；若弹出付费确认框会自动取消，绝不消耗钻石。")
	}
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Start).Children(func() {
		ui.Text(c, "体力商店").FontSize(kit.FNote).TextColor(kit.Ink2).Width(56).Shrink(0).Padding(kit.S0, 0, 0, 0)
		ui.Row(c).GapX(kit.S4).GapY(kit.S1).Wrap().Shrink(1).Children(func() {
			for i, it := range apItems {
				ui.Row(c).Key("ap-" + it[0]).Children(func() { ui.Checkbox(c, &s.shopAP[i], it[1]) })
			}
		})
	})
	kit.Note(c, "体力商店每项每日限购 2 次（10 AP/次），勾选后买满。只用金币、AP 和免费刷新，绝不消耗钻石。")
}

// gachaOptions 是「硬币扭蛋」勾上以后的选项（不勾就是不抽）。
func (s *state) gachaOptions(c *ui.Context) {
	mode := max(s.gachaMode-1, 0) // 勾上时只在「自动 1 次 / 自定义」之间选
	ui.Segmented(c, &mode, "自动 1 次", "自定义")
	s.gachaMode = mode + 1
	if s.gachaMode == 2 {
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Children(func() {
			for i, p := range gachaPools {
				ui.Text(c, p[1]).FontSize(kit.FNote).TextColor(kit.Ink2)
				ui.Row(c).Key("gacha-" + p[0]).Width(48).Children(func() {
					ui.TextInput(c, &s.gachaN[i]).Grow(1).Placeholder("0").FontSize(kit.FSmall)
				})
			}
		})
		kit.Note(c, fmt.Sprintf("每池单次上限 %d 抽（10 枚对应硬币/抽，不足则抽尽）。", MaxGacha))
	}
}

// ---- 弹窗 ----

func (s *state) openDaily(h plugin.Host) {
	s.dailyLoad(h)
	s.dailyOpen = true
}

func (s *state) openProduce(h plugin.Host) {
	s.recentAt, s.recentFresh = time.Time{}, false // 每次打开都重读：「接着打」的模式要看最新那局（#248 复审，N88）
	s.recentGen++
	s.loadRecent(h)
	s.search.load(h)
	s.produceOpen, s.produceKey = true, "" // 不预选：开局、续打都用掉培育次数，要自己点一项
}

// dialog 是两个弹窗共用的外框：标题、说明、可滚动的内容、底部「取消」+ 主按钮。主按钮点了返回 true。
func dialog(c *ui.Context, open *bool, key, title, note string, body func(), primary string, disabled bool, foot string) bool {
	clicked := false
	ui.Modal(c, open, func() {
		ui.Column(c).Key(key).Width(600).MaxHeight(720).Radius(kit.R20).Background(kit.Bg).Clip().Children(func() {
			ui.Column(c).Gap(kit.S1).Padding(kit.S5, kit.S6, kit.S4, kit.S6).BorderColor(kit.Line).BorderWidth(0, 0, kit.Hair, 0).Shrink(0).Children(func() {
				ui.Text(c, title).FontSize(kit.FHead).FontWeight(700).TextColor(kit.Ink)
				if note != "" {
					ui.Text(c, note).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
				}
			})
			ui.Scroll(c).Grow(1).Shrink(1).Children(func() {
				ui.Column(c).Gap(kit.S4).Padding(kit.S5, kit.S6).Children(body)
			})
			// 底部：说明 / 点不了的原因紧挨着按钮（11-30 critique：原来在对面，隔了整个弹窗宽）
			ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S4, kit.S6).BorderColor(kit.Line).BorderWidth(kit.Hair, 0, 0, 0).Shrink(0).Children(func() {
				ui.Spacer(c)
				if foot != "" {
					ui.Text(c, foot).FontSize(kit.FNote).TextColor(kit.Ink2).Shrink(1).MaxLines(2).Ellipsis("…")
				}
				if kit.Secondary(c, "取消").Key(key + "-cancel").Clicked() {
					*open = false
				}
				if kit.PrimaryOff(c, primary, disabled).Key(key+"-go").Clicked() && !disabled {
					clicked = true
				}
			})
		})
	})
	return clicked
}

func (s *state) overlay(c *ui.Context, h plugin.Host) {
	if s.dailyOpen {
		s.dailyDialog(c, h)
	}
	if s.produceOpen {
		s.produceDialog(c, h)
	}
}

func (s *state) dailyDialog(c *ui.Context, h plugin.Host) {
	n := len(s.dailyChosen())
	live := h.LiveJob() != ""
	foot := fmt.Sprintf("将按顺序做 %d 项；%s", n, s.dailySpend())
	switch {
	case n == 0:
		foot = "至少勾选一项"
	case live:
		foot = "有任务在跑，跑完再开始（勾选会先记住）"
	}
	if dialog(c, &s.dailyOpen, "daily-dialog", "领日常奖励", "勾选今天要做的项目，选择会记住，下次直接沿用。",
		func() { s.dailyChecklist(c, h) }, "开始", n == 0 || live, foot) {
		s.dailyOpen = false
		h.RunArgs("领日常奖励", s.dailyArgv(h))
	}
}

// produceOpt 是「开始培育」弹窗里的一个选项。
type produceOpt struct {
	key        string // 稳定的键（选中按它记，列表刷新不换人）
	title, sub string
	art, attr  string
	icon       *ui.SVG
	run        func(h plugin.Host)
	goStart    bool   // 选别的偶像：去开局页
	unknown    bool   // 接着打但不知道游戏里是哪种培育（读不到最近几局 / 没有培育记录）：不能开始
	why        string // unknown 时底部写的原因
}

func (s *state) produceOpts(h plugin.Host, cat *common.Catalog) []produceOpt {
	var out []produceOpt
	for _, r := range s.replays(h, cat) {
		sub := "按上次的设置新开一局（" + r.when + "）"
		if r.boost != "" {
			sub += " · " + r.boost
		}
		out = append(out, produceOpt{key: "replay:" + r.job, title: "再打一把 " + r.label, sub: sub, art: r.art, attr: r.attr, icon: kit.IcPlay, run: r.run})
	}
	kind := recentProduceKind(s.recent)
	sub := "按「" + modeName(kind) + "」接着打；游戏里要先停在培育中"
	why := ""
	switch {
	case s.recentFail && !s.recentOK:
		sub = "读不到最近几局，不知道游戏里是哪种培育；请去开局页选好模式再勾「接着游戏里正在进行的培育」"
		why = "读不到最近几局，不知道接哪种培育；去开局页选模式"
	case kind == "": // #360 CodeRabbit：没有培育记录就不知道游戏里是哪种，不按缺省模式猜
		sub = "最近没有培育记录，不知道游戏里是哪种培育；请去开局页选好模式再勾「接着游戏里正在进行的培育」"
		why = "最近没有培育记录，不知道接哪种培育；去开局页选模式"
	case s.recentFail:
		sub = "按「" + modeName(kind) + "」接着打（这次没读到最近几局，按上次读到的）；游戏里要停在培育中"
	}
	out = append(out, produceOpt{
		key:     "resume",
		title:   "接着游戏里正在进行的培育",
		sub:     sub,
		unknown: why != "",
		why:     why,
		icon:    kit.IcPlay,
		// 不直接开：不知道游戏里是哪张偶像卡（12-10 用户：原来不发 --idol，后端沿用上一局的偶像，打错人）。
		// 带上模式、勾好「接着打」去开局页，选了偶像卡再开始
		// 偶像卡清掉、要重新选：会话里上一次选的偶像预填着，顺手一点又是打错人（12-10 审查）；
		// 刷回忆不带（原来接着打从不带）；H.I.F 阶段按最近一局 H.I.F 的，不沿用开局页上次停的
		run: func(h plugin.Host) {
			for i, m := range modes {
				if m.id == kind {
					s.mode, s.resume = i, true
				}
			}
			s.pick.Chosen, s.farm = idol{}, false
			if kind == "hif" {
				s.hifMain = 0
				if lastHIFMode(s.recent) == "main" {
					s.hifMain = 1
				}
			}
			h.OpenPanel("start", "")
		},
	})
	out = append(out, produceOpt{key: "other", title: "选别的偶像", sub: "去开局页选模式、偶像和难度", icon: kit.IcSearch, goStart: true})
	return out
}

func (s *state) produceDialog(c *ui.Context, h plugin.Host) {
	opts := s.produceOpts(h, common.Shared)
	var pick *produceOpt
	for i := range opts {
		if opts[i].key == s.produceKey {
			pick = &opts[i]
			break
		}
	}
	if pick == nil {
		s.produceKey = "" // 选中的那项刷新后没了（比如再打一把的记录变了）：清掉，让人重选
	}
	loading := !s.recentFresh // 这次打开后还没读完最近几局：「接着打」的模式、「再打一把」的记录可能是旧的
	live := h.LiveJob() != ""
	primary, foot, disabled := "开始培育", "", false
	switch {
	case pick == nil:
		foot, disabled = "先选一种开始方式", true
	case pick.goStart:
		primary, foot = "去开局页", "到开局页选好以后再开始"
	case strings.HasPrefix(pick.key, "replay:"): // 主按钮写这一下做什么（11-30 critique：「开始培育」和标题重复）
		primary = "再打一把"
	case pick.key == "resume":
		primary = "去选偶像卡"
	}
	switch {
	case pick == nil, pick.goStart:
	case loading:
		foot, disabled = "正在读最近几局…", true
	case pick.unknown:
		foot, disabled = pick.why, true
	case live:
		foot, disabled = "有任务在跑，跑完再开始", true
	case pick.key == "resume": // 用户 11-30：接着打不会再用掉培育次数
		foot = "到开局页选好游戏里正在打的偶像卡再开始；接着打不另用培育次数"
	default:
		foot = "会用掉 1 次培育；非「全自动」档开始后还会再确认"
	}
	if dialog(c, &s.produceOpen, "produce-dialog", "开始培育", "选一种开始方式。",
		func() {
			if kit.Secondary(c, "选择育成设备").Key("home-device-picker").Clicked() {
				s.produceOpen = false
				h.OpenPanel("settings", "game")
			}
			ui.Column(c).Gap(kit.S3).Children(func() {
				for _, o := range opts {
					s.produceRow(c, o)
				}
			})
		}, primary, disabled, foot) && pick != nil {
		s.produceOpen = false
		if pick.goStart {
			s.resume = false // 选别的偶像是新开一局：之前「接着打」勾上的复位（12-10 审查）
			h.OpenPanel("start", "")
			return
		}
		pick.run(h)
	}
}

func (s *state) produceRow(c *ui.Context, o produceOpt) {
	on := o.key == s.produceKey
	b := ui.ButtonBase(c).Key("produce-opt-"+o.key).Label(o.title).Justify(ui.Start).AlignItems(ui.Center).Gap(kit.S4).
		Padding(kit.S3, kit.S4).Radius(kit.R12).Background(kit.CardBg).Border(kit.Hair, kit.Line)
	switch {
	case on:
		b = b.Border(1.5, kit.Brand).Background(kit.WarnT)
	case b.Hovered():
		b = b.Border(kit.Hair, kit.LineStr)
	}
	if b.Children(func() {
		// 单选圈
		ring := ui.Row(c).Size(18, 18).Radius(9).Center().Shrink(0).Border(1.5, kit.LineStr)
		if on {
			ring = ring.Border(1.5, kit.Brand)
		}
		ring.Children(func() {
			if on {
				ui.Box(c).Size(9, 9).Radius(5).Background(kit.Brand)
			}
		})
		if o.art != "" {
			kit.Thumb(c, o.art, 40, 40, 10)
		} else {
			ui.Column(c).Size(40, 40).Radius(10).Background(kit.BrandT).Center().Shrink(0).Children(func() {
				ui.Icon(c, o.icon).FontSize(kit.IconM).TextColor(kit.BrandInk)
			})
		}
		ui.Column(c).Gap(kit.S0).Grow(1).Shrink(1).Children(func() {
			ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
				if o.attr != "" {
					ui.Box(c).Size(7, 7).Radius(4).Background(kit.AttrColor(o.attr))
					ui.Text(c, labels.Attr(o.attr)).FontSize(kit.FTag).TextColor(kit.Ink3)
				}
				ui.Text(c, o.title).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).MaxLines(1).Ellipsis("…")
			})
			ui.Text(c, o.sub).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
		})
		if strings.HasPrefix(o.key, "replay:") { // 再打一把会用掉培育次数，选之前就看得到（接着打不会，用户 11-30 定）
			bg := kit.WarnT
			if on { // 选中行底色也是浅橙：标签换白底，不然看不出是个标签
				bg = kit.CardBg
			}
			kit.Tag(c, "用 1 次培育", kit.WarnInk, bg).Shrink(0)
		}
	}).Clicked() {
		s.produceKey = o.key
	}
}

// recentProduceKind 是「接着打」接的模式：最近一局培育任务（H.I.F / 初 / N.I.A）的模式；
// 没有培育记录时返回 ""：不知道游戏里是哪种培育，不猜（原来猜 H.I.F，#360 CodeRabbit）。
func recentProduceKind(recent []plugin.Job) string {
	best, at := "", 0.0
	for _, j := range recent {
		switch j.Kind {
		case "hif", "hajime", "nia":
			if j.StartedAt > at {
				best, at = j.Kind, j.StartedAt
			}
		}
	}
	return best
}

// lastHIFMode 是最近一局 H.I.F 任务的阶段（qualify / main）；没有记录时 ""。
func lastHIFMode(recent []plugin.Job) string {
	best, at := "", -1.0
	for _, j := range recent {
		if j.Kind == "hif" && j.StartedAt > at {
			best, at = "qualify", j.StartedAt
			if m, _ := j.Params["mode"].(string); m != "" {
				best = m
			}
		}
	}
	return best
}

// replay 是「再打一把」的一项：最近两局里不同的偶像 + 模式、能按上次参数重开的。
type replayItem struct {
	job                    string // 任务编号：弹窗里按它选（同一偶像两张卡、同模式时 label 会一样，#248 复审）
	label, when, art, attr string
	full                   string // 带【卡名】的全名：label 重名时换成它
	boost                  string // 这一局用不用双倍券（本次的选择，不是上次那局的）
	run                    func(h plugin.Host)
}

func (s *state) replays(h plugin.Host, cat *common.Catalog) []replayItem {
	s.loadRecent(h)
	var out []replayItem
	seen := map[string]bool{}
	for _, j := range s.recent {
		if len(out) == 2 {
			break
		}
		id, _ := j.Params["idol"].(string)
		if j.Params["chained"] == true {
			continue // 选拔后接着开的本战：再打一把落到前面那条选拔记录上（选拔 → 本战），不单开本战
		}
		if id == "" || (j.Kind != "hajime" && j.Kind != "nia" && j.Kind != "hif" && j.Kind != "tower") || seen[id+j.Kind] {
			continue
		}
		e := cat.Get(h, id)
		if e == nil && j.Kind != "tower" {
			continue
		}
		// 偶像之路的参数是偶像名（不是卡编号），资料库里查不到：直接用名字，不放卡面（CodeRabbit #197）
		name, full, mode := id, id, modeName(j.Kind)
		if e != nil {
			name, full = shortIdol(e.Name), e.Name
		}
		// 重放不了的记录（刷回忆的局等）不占名额、不写 seen：同一偶像 + 模式更早的普通局照样能出（CodeRabbit #198）
		rj := j
		if j.Kind != "tower" { // 新开的培育按现在的「使用双倍券」选择开（旧记录没有这一项）
			s.search.load(h)
			rj.Params = s.search.withBoost(j.Params)
			if eventKind(j.Kind) { // H.I.F / 初 / N.I.A 也按现在的「活动模式」选择开；H.I.F 还按「打完选拔接着打本战」
				rj.Params = s.search.withEvent(j.Kind, rj.Params)
				if j.Kind == "hif" {
					rj.Params = s.search.withThenMain(rj.Params)
				}
			}
		}
		run := replay(rj, name, mode)
		if run == nil {
			continue
		}
		seen[id+j.Kind] = true
		key := j.ID
		if key == "" { // 老记录没有编号：卡 + 模式（seen 保证不重复）
			key = id + "@" + j.Kind
		}
		it := replayItem{job: key, label: mode + " · " + name, full: mode + " · " + full, when: "上次 " + time.Unix(int64(j.StartedAt), 0).Format("01-02") + " · " + labels.State(j.State), run: run}
		if j.Kind != "tower" {
			it.boost = s.search.boostLabel()
			if eventKind(j.Kind) && s.search.useEvent() {
				it.boost += " · 活动模式"
			}
			if j.Kind == "hif" && rj.Params["then_main"] == true {
				it.boost += " · 接着打本战"
			}
		}
		if e != nil {
			it.art, it.attr = cat.Sprite(h, e.Asset), e.Attr
		}
		out = append(out, it)
	}
	if len(out) == 2 && out[0].label == out[1].label { // 同一偶像两张卡、同一模式：写全名分开
		for i := range out {
			out[i].label = out[i].full
		}
	}
	return out
}
