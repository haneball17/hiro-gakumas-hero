// Package start 是内置的「开局」插件：开局面板、确认卡解读、最近几局的上下文（设计稿 §5.3）。
package start

import (
	"context"
	"encoding/json"
	"fmt"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/common"
)

type mode struct {
	id, name, desc string
	diffs          []string // 难度（空 = 没有难度）
}

var modes = []mode{
	{"hif", "H.I.F", "选拔刷回忆，本战冲分（本战消耗 1 份选拔回忆）。", nil},
	{"hajime", "初", "定期公演「初」：REGULAR / PRO / MASTER / LEGEND。", []string{"regular", "pro", "master", "legend"}},
	{"nia", "N.I.A", "PRO / MASTER，遇到未知页面自动暂停接管。", []string{"pro", "master"}},
	{"tower", "偶像之路", "按偶像路线逐层推进，优先三星。", nil},
	{"daily", "日常", "自动清理日常任务、活动费、礼物、竞赛与商店，不消耗钻石。", nil},
}

func modeName(kind string) string {
	for _, m := range modes {
		if m.id == kind {
			return m.name
		}
	}
	return labels.Kind(kind)
}

// hasDiffs 是这种培育开新局要不要选难度（初 / N.I.A）。
func hasDiffs(kind string) bool {
	for _, m := range modes {
		if m.id == kind {
			return len(m.diffs) > 0
		}
	}
	return false
}

// 默认难度（和 agent 提示词的固定流程一致：初 regular，N.I.A pro）。
func defaultDiff(kind string) string {
	switch kind {
	case "hajime":
		return "regular"
	case "nia":
		return "pro"
	}
	return ""
}

type idol = common.IdolItem

type state struct {
	mode   int
	resume bool
	// 刷回忆（只有「初」，HIRO_FARM=bad，实验）：BAD 育成、目标评价 B；farmTarget 是转写目标技能卡 id（可空）
	farm       bool
	farmTarget string
	hifMain    int // 0 选拔 1 本战
	diff       int
	pick       common.IdolPicker // 偶像卡（和编成方案页共用的选择器）
	search     searchState       // 考试出牌：按场次选快速 / 搜索（examsearch.go）

	// 日常的选项（11-26）：竞赛挑哪个对手、商店买什么、硬币扭蛋抽哪个
	contestPick int     // 0 综合力最低 1/2/3 第几个
	shopMode    int     // 0 不买 1 推荐商品 2 全部（零值 = 不花钱，#122 review：老用户照常点日常不该第一次就花金币）
	shopItems   string  // 另外要买的商品名，逗号分隔
	shopRefresh bool    // 买完用每日 1 次的免费刷新再买一轮（缺省不勾）
	shopAP      [4]bool // 体力商店买哪几样（apItems 的顺序）
	gachaMode   int     // 0 不抽 1 自动抽 1 次 2 自己定
	gachaN      [4]string
	// 日常选项存盘（dailyprefs.go）
	dailyLoaded bool
	dailyPath   string
	dailySaved  dailyPrefs
	dailyErr    string // 日常选项没存上的原因（存上了清空）
	plan        *planBrief
	planAt      time.Time

	recent        []plugin.Job
	recentAt      time.Time
	recentLoading bool
}

type planBrief struct {
	Idol struct {
		Name string `json:"name"`
	} `json:"idol"`
	Support struct {
		Set *int `json:"set"`
		Own []struct {
			ID    string `json:"id"`
			Name  string `json:"name"`
			Level *int   `json:"level"`
		} `json:"own"`
		Rental *struct {
			ID        string `json:"id"`
			Name      string `json:"name"`
			Estimated bool   `json:"estimated"`
		} `json:"rental"`
	} `json:"support"`
	Memory struct {
		Set    *int `json:"set"`
		Chosen []struct {
			CardID  string `json:"card_id"`
			Name    string `json:"name"`
			Timing  string `json:"timing"`
			Upgrade int    `json:"upgrade"`
		} `json:"chosen"`
	} `json:"memory"`
}

// groups 是方案里的支援卡（自有 + 租借，共 6 格）和回忆，确认卡里逐项列出（11-25 review：只列两张、没有回忆）。
func (pl *planBrief) groups(h plugin.Host, cat *common.Catalog) []plugin.ExplainGroup {
	name := func(id, ja string) string {
		if id != "" {
			if en := cat.Get(h, id); en != nil && en.Name != "" {
				return en.Name
			}
		}
		if ja != "" {
			return ja
		}
		return "?"
	}
	sup := plugin.ExplainGroup{Title: "支援卡"}
	for _, o := range pl.Support.Own {
		nm := name(o.ID, o.Name)
		it := plugin.ExplainItem{Thumb: cat.Sprite(h, "support-"+o.ID), Name: nm}
		lv := ""
		if o.Level != nil {
			lv = fmt.Sprintf("Lv%d", *o.Level)
			it.Note = lv
		}
		it.Tip = common.Tip(cat.Get(h, o.ID), common.Both(nm, o.Name), lv)
		sup.Items = append(sup.Items, it)
	}
	if r := pl.Support.Rental; r != nil {
		it := plugin.ExplainItem{Tag: "租借", Name: name(r.ID, r.Name)}
		if r.ID != "" {
			it.Thumb = cat.Sprite(h, "support-"+r.ID)
		}
		if r.ID == "" && r.Name == "" {
			it.Name = "开局时按实际列表挑"
		}
		note := "租借：开局时从好友的支援卡里借这一张"
		if r.Estimated {
			it.Note = "估算"
			note += "（按常见等级估算）"
		}
		it.Tip = common.Tip(cat.Get(h, r.ID), common.Both(it.Name, r.Name), note)
		sup.Items = append(sup.Items, it)
	}
	mem := plugin.ExplainGroup{Title: "回忆"}
	for _, m := range pl.Memory.Chosen {
		nm := name(m.CardID, m.Name) + strings.Repeat("+", m.Upgrade)
		it := plugin.ExplainItem{Tag: labels.Timing(m.Timing), Name: nm}
		if e := cat.Get(h, m.CardID); e != nil && e.Asset != "" {
			it.Thumb = cat.Sprite(h, e.Asset)
		}
		it.Tip = common.Tip(cat.Get(h, m.CardID), common.Both(nm, m.Name+strings.Repeat("+", m.Upgrade)), "用在："+labels.Timing(m.Timing))
		mem.Items = append(mem.Items, it)
	}
	var out []plugin.ExplainGroup
	for _, g := range []plugin.ExplainGroup{sup, mem} {
		if len(g.Items) > 0 {
			out = append(out, g)
		}
	}
	return out
}

// New 建开局插件。
func New() *plugin.Plugin {
	s := &state{mode: 1}
	cat := common.Shared
	return &plugin.Plugin{
		ID:    "start",
		Name:  "开局",
		Icon:  kit.IcPlay,
		Tools: []string{"run start", "pending list"},
		Commands: []plugin.Command{
			{Name: "开局", Hint: "选择模式、偶像与难度开始培育"},
		},
		Chips: []plugin.Chip{
			{Label: "/开局", Say: "/开局"},
			{Label: "继续当前培育", Run: func(h plugin.Host) {
				// 带上开局页存的「考试出牌」（选拔、本战两组都带；CodeRabbit #197：原来不带，按启动环境搜索）
				s.search.load(h)
				// 读最近一局在后台做：点击处理在界面线程，服务没起时 run status 要起命令行进程，同步读会卡住界面（CodeRabbit #241）
				h.Go(func() func() {
					kind := resumeKind(h)
					return func() {
						argv := append([]string{"run", "start", kind, "--command", "resume"}, s.search.args(examGroups(kind, 0, true))...)
						h.RunArgs("继续当前培育", argv)
					}
				})
			}},
			{Label: "领日常奖励", Run: func(h plugin.Host) {
				h.RunArgs("领日常奖励", s.dailyArgv(h))
			}},
		},
		// 日常的选项多了（竞赛对手、商店、体力商店、扭蛋），单独一页（11-26 两种界面方案）
		Nav: []plugin.NavItem{
			{Label: "开局", Icon: kit.IcPlay, Route: ""},
			{Label: "日常", Icon: kit.IcCalendar, Route: "daily"},
		},
		Panel: func(c *ui.Context, h plugin.Host, route string) {
			if route == "daily" {
				s.dailyPanel(c, h)
				return
			}
			s.panel(c, h)
		},
		OnJobEnd: func(_ plugin.Host, _ string, v *plugin.JobView) {
			if v != nil && v.Job != nil && v.Job.Kind == "scan-idols" {
				s.pick.Reload() // 扫完偶像卡：下次画面板重读列表（原来只读一次，要重开程序才看得到）
			}
			s.recentAt = time.Time{} // 「最近几局」也重读
		},
		Explain: func(h plugin.Host, p hiroapi.Pending) (plugin.Explained, bool) {
			return s.explain(h, cat, p)
		},
		Starters:     func(h plugin.Host) []plugin.Starter { return s.starters(h, cat) },
		ContextTitle: "最近几局",
		Context:      func(ctx context.Context, h plugin.Host) string { return recent(ctx, h, cat) },
	}
}

// ---- 确认卡解读 ----

// planOf 是待确认里固定的编成方案摘要（CLI 出待确认时存的快照）。确认卡只看这一份：
// 原来每分钟去读一次 plan show，方案期间重新出过，卡上和 confirm 时实际写进游戏的就不一样了（PR #79 CodeRabbit）。
// 没有快照（旧 CLI 出的待确认、或这个任务不读方案）时返回 nil。
func planOf(p hiroapi.Pending) *planBrief {
	if len(p.Plan) == 0 {
		return nil
	}
	raw, err := json.Marshal(p.Plan)
	if err != nil {
		return nil
	}
	var pl planBrief
	if json.Unmarshal(raw, &pl) != nil {
		return nil
	}
	return &pl
}

// 代价行：标明这件事会消耗或改动什么。
const (
	costProduce  = "将消耗 1 次培育"
	costReadOnly = "仅读取画面，不修改数据"
)

func (s *state) explain(h plugin.Host, cat *common.Catalog, p hiroapi.Pending) (plugin.Explained, bool) {
	r, ok := common.RunArgsOf(p)
	if !ok {
		return plugin.Explained{}, false
	}
	name := modeName(r.Kind)
	dry := r.Flags["dry-run"] == "true"
	e := plugin.Explained{Title: name, Cost: "将操作游戏"}
	produce := false
	switch {
	case r.Flags["command"] == "resume":
		e.Title, e.Cost = "继续 "+name, "继续游戏内进行中的培育"
	case r.Kind == "hajime" || r.Kind == "nia" || r.Kind == "tower":
		e.Title, e.Cost, produce = "开局 · "+name, costProduce, true
	case r.Kind == "hif":
		produce = true
		if r.Flags["mode"] == "main" {
			e.Title, e.Cost = "开局 · H.I.F 本战", "将消耗 1 份选拔回忆"
		} else {
			e.Title, e.Cost = "开局 · H.I.F 选拔", costProduce
		}
	case r.Kind == "daily":
		e.Title, e.Cost = "领日常奖励", "不消耗钻石（商店用金币，扭蛋用对应硬币）"
		if v := r.Flags["contest-pick"]; v != "" && v != "lowest" {
			e.Rows = append(e.Rows, [2]string{"竞赛对手", "第 " + v + " 位"})
		} else {
			e.Rows = append(e.Rows, [2]string{"竞赛对手", "综合力最低"})
		}
		// 商店 / 扭蛋总是写出来：没传就是不买 / 不抽（review：确认卡上看不出会不会花マニー）
		e.Rows = append(e.Rows, [2]string{"金币商店", map[string]string{"recommended": "推荐", "all": "全部", "off": "不买", "": "不买"}[r.Flags["shop"]]})
		if v := r.Flags["shop-items"]; v != "" && r.Flags["shop"] != "" && r.Flags["shop"] != "off" {
			e.Rows = append(e.Rows, [2]string{"额外购买", v})
		}
		if r.Flags["shop-refresh"] == "on" && r.Flags["shop"] != "" && r.Flags["shop"] != "off" {
			e.Rows = append(e.Rows, [2]string{"免费刷新", "买完后使用每日免费刷新再买一轮"})
		}
		if v := r.Flags["shop-ap"]; v != "" {
			var names []string
			for _, k := range strings.Split(v, ",") {
				for _, it := range apItems {
					if it[0] == k {
						names = append(names, it[1])
					}
				}
			}
			e.Rows = append(e.Rows, [2]string{"体力商店", strings.Join(names, "、")})
		}
		e.Rows = append(e.Rows, [2]string{"硬币扭蛋", gachaLabel(r.Flags["coin-gacha"])})
	case r.Kind == "check-settings" && r.Flags["fix"] == "true":
		e.Title, e.Cost = "修正游戏设置", "仅调整快进与跳过演出等 5 项开关"
	case strings.HasPrefix(r.Kind, "scan-") || r.Kind == "check-settings" || r.Kind == "selftest":
		e.Cost = costReadOnly
	case r.Kind == "write-formation":
		if dry {
			e.Title, e.Cost = "对比编成差异", costReadOnly
		} else {
			e.Title, e.Cost = "写入游戏编成", "将修改游戏内编成"
		}
		if sc := r.Flags["scenario"]; sc != "" {
			e.Subtitle = modeName(sc) + " 编成"
		}
		pl := planOf(p)
		if pl != nil {
			e.Groups = pl.groups(h, cat)
		}
		if !dry {
			if row, ok := writeSetsRow(r.Flags, pl, p.Access); ok {
				e.Rows = append(e.Rows, row)
			}
		}
		return e, true
	case r.Kind == "main-task":
		e.Title = "执行初星课题"
	case r.Kind == "story":
		e.Title = "阅读初星剧情"
		if ch := r.Flags["chapter"]; ch != "" {
			e.Subtitle = "第 " + ch + " 章"
		}
	case r.Kind == "contest-unit":
		if dry {
			e.Title, e.Cost = "查看竞赛编队总合力", costReadOnly
		} else {
			e.Title, e.Cost = "自动竞赛编队", "将重排竞赛编队"
		}
	}
	var sub []string
	if id := r.Flags["idol"]; id != "" {
		if en := cat.Get(h, id); en != nil {
			sub = append(sub, en.Name)
			e.Attr = en.Attr
			e.Art = cat.Sprite(h, en.Asset)
		} else {
			sub = append(sub, id)
		}
	}
	if d := r.Flags["difficulty"]; d != "" {
		sub = append(sub, strings.ToUpper(d))
	} else if d := defaultDiff(r.Kind); d != "" && r.Flags["command"] != "resume" {
		sub = append(sub, strings.ToUpper(d))
	}
	if len(sub) > 0 {
		e.Subtitle = strings.Join(sub, " · ")
	}
	if produce && r.Flags["idol"] != "" && r.Flags["command"] != "resume" {
		switch {
		case r.Flags["support-set"] != "" || r.Flags["memory-set"] != "":
			e.Rows = append(e.Rows, [2]string{"编成", fmt.Sprintf("游戏里的支援卡 %s 号、回忆 %s 号", or(r.Flags["support-set"], "当前"), or(r.Flags["memory-set"], "当前"))})
		default:
			pl := planOf(p)
			switch {
			case pl != nil && pl.Support.Set != nil:
				e.Rows = append(e.Rows, [2]string{"编成", fmt.Sprintf("沿用编成方案（支援卡 %d 号、回忆 %s 号）", *pl.Support.Set, intOr(pl.Memory.Set))})
				e.Groups = pl.groups(h, cat)
			case pl != nil && r.Flags["prepare"] == "true":
				// G1-F3（11-26）：方案还没定编成号，开局前在同一个任务里挑空着的编成位写进去；原来这里落到「沿用当前编成」，和上面那句说反了
				e.Rows = append(e.Rows, [2]string{"编成", "按编成方案（开局前自动选编成位写入）"})
				e.Groups = pl.groups(h, cat)
			default:
				e.Rows = append(e.Rows, [2]string{"编成", "沿用游戏当前编成"})
			}
		}
		if note := r.Flags["prepare-note"]; note != "" && r.Flags["prepare"] == "true" {
			e.Rows = append(e.Rows, [2]string{"开局前", note})
		}
		if row, ok := overwriteRow(r.Flags); ok {
			e.Rows = append(e.Rows, row)
		}
		if a := r.Flags["main-attr"]; a != "" {
			e.Rows = append(e.Rows, [2]string{"主属性", labels.Attr(a)})
		}
	}
	if r.Flags["farm"] == "bad" {
		var names []string // 填的是卡编号时显示卡名（CodeRabbit #198：确认卡上不露编号）
		for _, t := range strings.Split(r.Flags["farm-target"], ",") {
			if t = strings.TrimSpace(t); t == "" {
				continue
			}
			if en := cat.Get(h, t); en != nil && en.Name != "" {
				t = en.Name
			}
			names = append(names, t)
		}
		target := strings.Join(names, "、")
		if target == "" {
			target = "回忆编成里带的卡"
		}
		e.Rows = append(e.Rows, [2]string{"刷回忆", "BAD 育成，目标评价 B（实验）"}, [2]string{"转写目标", target})
	}
	if row, ok := examSearchRow(r.Kind, r.Flags); ok {
		e.Rows = append(e.Rows, row)
	}
	return e, true
}

// writeSetsRow 是写编成确认卡上「写进第几号、会不会换掉原来的卡」那一行（N35，G1 第 3 轮 11-26：
// 卡上只有方案内容，写进第几号要翻待确认文件才知道；D23 那次就是靠查文件确认回忆写的是空着的 12 号）。
func writeSetsRow(flags map[string]string, pl *planBrief, access string) ([2]string, bool) {
	set := func(flag string, fromPlan *int) string {
		if v := flags[flag]; v != "" {
			return v
		}
		if fromPlan != nil {
			return strconv.Itoa(*fromPlan)
		}
		return ""
	}
	var sup, mem string
	if pl != nil {
		sup, mem = set("support-set", pl.Support.Set), set("memory-set", pl.Memory.Set)
	} else {
		sup, mem = set("support-set", nil), set("memory-set", nil)
	}
	what := flags["what"]
	var parts []string
	if sup != "" && (what == "" || strings.Contains(what, "support")) {
		parts = append(parts, "支援卡编成 "+sup+" 号")
	}
	if mem != "" && (what == "" || strings.Contains(what, "memory")) {
		parts = append(parts, "回忆编成 "+mem+" 号")
	}
	if len(parts) == 0 {
		return [2]string{}, false
	}
	text := strings.Join(parts, "、")
	switch access {
	case "overwrite":
		text += "（将覆盖原有编成）"
	case "blank":
		text += "（空位）"
	}
	return [2]string{"目标编成位", text}, true
}

// overwriteRow 是开局确认卡上「点名的编成位」那一行（N65，G1 第 5 轮 11-27）：玩家在对话里点名同意覆盖（--overwrite memory=13），
// 卡上要写明会换掉第几号编成里原来的卡，玩家点确认才写。号码只认 --overwrite 里写的，不从别处猜。
func overwriteRow(flags map[string]string) ([2]string, bool) {
	ov := flags["overwrite"]
	if ov == "" || flags["prepare"] != "true" {
		return [2]string{}, false
	}
	label := map[string]string{"support": "支援卡", "memory": "回忆"}
	var parts []string
	for _, item := range strings.Split(ov, ",") {
		w, n, ok := strings.Cut(strings.TrimSpace(item), "=")
		if !ok || label[w] == "" || strings.TrimSpace(n) == "" {
			continue
		}
		parts = append(parts, label[w]+"编成 "+strings.TrimSpace(n)+" 号")
	}
	if len(parts) == 0 {
		return [2]string{}, false
	}
	return [2]string{"指定覆盖", strings.Join(parts, "、") + "（将覆盖原有编成）"}, true
}

func or(s, d string) string {
	if s == "" {
		return d
	}
	return s
}

func intOr(p *int) string {
	if p == nil {
		return "?"
	}
	return fmt.Sprint(*p)
}

// ---- 面板 ----

func (s *state) panel(c *ui.Context, h plugin.Host) {
	m := modes[s.mode]
	kit.Section(c, "模式")
	ui.Row(c).Gap(6).Wrap().Children(func() {
		for i, x := range modes {
			b := ui.Button(c, x.name).Key("mode-"+x.id).FontSize(kit.FSmall).Padding(6, 12).Radius(99)
			if i == s.mode {
				b = b.Background(kit.BrandT).TextColor(kit.WarnInk).Border(kit.Hair, kit.Warn)
			} else {
				b = b.Background(kit.CardBg).TextColor(kit.Ink2).Border(kit.Hair, kit.Line)
			}
			if b.Clicked() && s.mode != i {
				s.mode, s.diff = i, 0
			}
		}
	})
	kit.Note(c, m.desc)
	produce := m.id == "hif" || m.id == "hajime" || m.id == "nia"
	if produce {
		ui.Checkbox(c, &s.resume, "继续当前培育")
	}
	if m.id == "hajime" {
		kit.Section(c, "刷回忆（实验）")
		ui.Row(c).Key("farm-bad").Children(func() {
			ui.Checkbox(c, &s.farm, "BAD 育成刷回忆（目标评价 B）")
		}).Tooltip("仅拿取转写目标、初始卡与偶像固有卡，练习课卡线不通过，以 B 评价通关。租借回忆需在游戏内手动选择。")
		if s.farm {
			ui.Row(c).Key("farm-target").Children(func() {
				ui.TextInput(c, &s.farmTarget).Grow(1).Placeholder("转写目标（必填）：技能卡名或编号，逗号分隔，如 輝くキミへ").FontSize(kit.FSmall)
			})
			kit.Note(c, "需先在游戏内选好租借回忆并点击「開始する」，再勾选「继续当前培育」并选择偶像卡。")
		}
	}
	if m.id == "hif" {
		kit.Section(c, "阶段")
		ui.Segmented(c, &s.hifMain, "选拔", "本战")
	}
	if len(m.diffs) > 0 && !s.resume {
		kit.Section(c, "难度")
		names := make([]string, len(m.diffs))
		for i, d := range m.diffs {
			names[i] = strings.ToUpper(d)
		}
		s.diff = min(s.diff, len(names)-1)
		ui.Segmented(c, &s.diff, names...)
	}
	if m.id == "daily" {
		s.dailyOptions(c, h)
	}
	s.search.draw(c, h, examGroups(m.id, s.hifMain, s.resume))
	needIdol := (produce && !s.resume) || m.id == "tower" || (m.id == "hajime" && s.farm)
	if needIdol {
		s.pick.Draw(c, h, "start")
	}
	args, label := s.args()
	ui.Row(c).Gap(8).AlignItems(ui.Center).Padding(8, 0, 0, 0).Children(func() {
		if label != "" {
			kit.Note(c, label).Shrink(1)
		}
		ui.Spacer(c)
		if kit.Primary(c, "开始").Disabled(args == nil).Clicked() && args != nil {
			h.RunArgs(label, args)
		}
	})
}

// dailyArgv 是按日常页现在的选项领日常的整条命令。
func (s *state) dailyArgv(h plugin.Host) []string {
	s.dailyLoad(h) // 没打开过日常页也按上次存的选项
	return append([]string{"run", "start", "daily"}, s.dailyArgs()...)
}

// dailyPanel 是单独的「日常」页：说明、几项选项、开始日常。
func (s *state) dailyPanel(c *ui.Context, h plugin.Host) {
	for _, m := range modes {
		if m.id == "daily" {
			kit.Note(c, m.desc)
		}
	}
	s.dailyOptions(c, h)
	ui.Row(c).Gap(8).AlignItems(ui.Center).Padding(8, 0, 0, 0).Children(func() {
		ui.Spacer(c)
		if kit.Primary(c, "开始日常").Key("daily-go").Clicked() {
			h.RunArgs("领日常奖励", s.dailyArgv(h))
		}
	})
}

var apItems = [4][2]string{{"pt", "支援强化点数获取提升"}, {"note", "笔记获取数提升"}, {"retry", "再挑战券"}, {"regen", "回忆再生成券"}}

var gachaPools = [4][2]string{{"friend", "友情"}, {"sense", "感性"}, {"logic", "理性"}, {"anomaly", "非凡"}}

// dailyOptions 是日常的几个选项（竞赛对手、商店、硬币扭蛋）。
func (s *state) dailyOptions(c *ui.Context, h plugin.Host) {
	s.dailyLoad(h)
	defer s.dailySave()
	if s.dailyErr != "" {
		ui.Text(c, "日常选项保存失败："+s.dailyErr+"。将自动重试，未保存前重开会恢复上次设置。").FontSize(kit.FNote).TextColor(kit.Bad).Wrap()
	}
	kit.Section(c, "竞赛对手")
	ui.Segmented(c, &s.contestPick, "综合力最低", "第 1 位", "第 2 位", "第 3 位")
	kit.Note(c, "每日 5 场，按列表顺序匹配对手。")
	kit.Section(c, "金币商店")
	ui.Row(c).Key("shop-mode").Children(func() {
		ui.Segmented(c, &s.shopMode, "不买", "推荐", "全部")
	}).Tooltip("仅消耗金币，绝不消耗钻石。若当日未购买且无推荐商品，则自动买最便宜的 1 件以完成日常任务。")
	if s.shopMode != 0 { // 「额外购买」是推荐 / 全部的补充，不买时不显示也不传（#122 review）
		ui.Row(c).Key("shop-items").Children(func() {
			ui.TextInput(c, &s.shopItems).Grow(1).Placeholder("额外购买（可选）：商品名，逗号分隔，如 仓本千奈的碎片,再挑战券").FontSize(kit.FSmall)
		})
		ui.Row(c).Key("shop-refresh").Children(func() {
			ui.Checkbox(c, &s.shopRefresh, "使用每日免费刷新")
		}).Tooltip("仅在右上角显示「リスト更新:1回無料」时触发；若弹出付费确认框会自动取消，绝不消耗钻石。")
		kit.Note(c, "仅消耗金币与免费刷新，绝不消耗钻石。")
	}
	kit.Section(c, "体力商店")
	ui.Column(c).Gap(4).Children(func() {
		for i, it := range apItems {
			ui.Row(c).Key("ap-" + it[0]).Children(func() { ui.Checkbox(c, &s.shopAP[i], it[1]) })
		}
	})
	kit.Note(c, "每项每日限购 2 次（10 AP/次），勾选后买满。")
	kit.Section(c, "硬币扭蛋")
	ui.Segmented(c, &s.gachaMode, "不抽", "自动 1 次", "自定义")
	if s.gachaMode == 2 {
		ui.Row(c).Gap(8).AlignItems(ui.Center).Wrap().Children(func() {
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

// MaxGacha 是每个池一次最多抽几次（和 hiro.daily.coin_gacha.MAX_TIMES 一样，#122 review）。
const MaxGacha = 10

// gachaLabel 把 --coin-gacha 的值说成人话（「友情 2 次、感性 1 次」）。
func gachaLabel(v string) string {
	switch v {
	case "", "off":
		return "不抽"
	case "auto":
		return "自动 1 次"
	}
	var parts []string
	for _, p := range strings.Split(v, ",") {
		k, n, _ := strings.Cut(p, ":")
		for _, g := range gachaPools {
			if g[0] == k {
				parts = append(parts, g[1]+" "+n+" 次")
			}
		}
	}
	return strings.Join(parts, "、")
}

// dailyArgs 是日常选项对应的 run start 参数。
func (s *state) dailyArgs() []string {
	var a []string
	if s.contestPick > 0 {
		a = append(a, "--contest-pick", fmt.Sprint(s.contestPick))
	}
	// 商店、扭蛋在命令行缺省是关的（花マニー / 币的事默认不做，review）：这里总是显式传选的那项
	a = append(a, "--shop", []string{"off", "recommended", "all"}[s.shopMode])
	if s.shopRefresh && s.shopMode != 0 {
		a = append(a, "--shop-refresh", "on")
	}
	if t := strings.TrimSpace(strings.ReplaceAll(s.shopItems, "，", ",")); t != "" && s.shopMode != 0 {
		a = append(a, "--shop-items", t)
	}
	var ap []string
	for i, it := range apItems {
		if s.shopAP[i] {
			ap = append(ap, it[0])
		}
	}
	if len(ap) > 0 {
		a = append(a, "--shop-ap", strings.Join(ap, ","))
	}
	switch s.gachaMode {
	case 0:
		a = append(a, "--coin-gacha", "off")
	case 1:
		a = append(a, "--coin-gacha", "auto")
	case 2:
		var parts []string
		for i, p := range gachaPools {
			n := 0
			if _, err := fmt.Sscanf(strings.TrimSpace(s.gachaN[i]), "%d", &n); err == nil && n > 0 {
				n = min(n, MaxGacha)
				parts = append(parts, fmt.Sprintf("%s:%d", p[0], n))
			}
		}
		if len(parts) > 0 {
			a = append(a, "--coin-gacha", strings.Join(parts, ","))
		} else {
			a = append(a, "--coin-gacha", "off")
		}
	}
	return a
}

func rank(r string) int {
	switch r {
	case "SSR":
		return 0
	case "SR":
		return 1
	case "R":
		return 2
	}
	return 3
}

// args 是面板现在选的东西对应的 run start 参数和给人看的一句话；缺东西时 args 为 nil。
func (s *state) args() ([]string, string) {
	m := modes[s.mode]
	a := []string{"run", "start", m.id}
	switch m.id {
	case "daily":
		return append(a, s.dailyArgs()...), "领日常奖励"
	case "tower":
		if s.pick.Chosen.ID == "" {
			return nil, ""
		}
		// 偶像之路按偶像名找路线，传卡编号会在列表页停下（CodeRabbit #122）
		return append(a, "--idol", s.pick.Chosen.BareIdol()), "开局 · 偶像之路（" + s.pick.Chosen.Name + "）"
	}
	if s.resume {
		a = append(a, "--command", "resume")
	} else {
		a = append(a, "--command", "new")
	}
	if m.id == "hif" {
		a = append(a, "--mode", []string{"qualify", "main"}[s.hifMain])
	}
	a = append(a, s.search.args(examGroups(m.id, s.hifMain, s.resume))...)
	farm := m.id == "hajime" && s.farm
	if farm && !s.resume {
		// 程序不会选租借回忆：新开一局会按游戏当前的回忆开，花了 AP 却几乎不是目标回忆（审查 #198 第 8 条）
		return nil, "刷回忆需先在游戏内选好租借回忆并点击「開始する」，再勾选「继续当前培育」"
	}
	if farm {
		// 转写目标必填：不填时没有可靠的来源（租借回忆不在编成方案里），相谈删卡会连目标一起删
		t := strings.TrimSpace(strings.ReplaceAll(s.farmTarget, "，", ","))
		if t == "" {
			return nil, ""
		}
		a = append(a, "--farm", "bad", "--farm-target", t)
	}
	if s.resume && !farm {
		return a, "继续 " + m.name
	}
	if s.pick.Chosen.ID == "" {
		return nil, ""
	}
	a = append(a, "--idol", s.pick.Chosen.ID)
	if s.resume { // 刷回忆接着打：带上偶像卡（考试出牌要知道是谁）
		return a, "继续 " + m.name + "（刷回忆 · " + s.pick.Chosen.Name + "）"
	}
	if len(m.diffs) > 0 {
		a = append(a, "--difficulty", m.diffs[min(s.diff, len(m.diffs)-1)])
	}
	return a, "开局 · " + m.name + "（" + s.pick.Chosen.Name + "）"
}

// resumeKind：「继续当前培育」接的是哪种培育——最近一局培育任务（H.I.F / 初 / N.I.A）的模式；读不到或没有时按 H.I.F。
// N88（11-29 Mac G2）：原来写死 hif，游戏里进行中的是 N.I.A 时也弹「继续 H.I.F」，按了会用 H.I.F 的逻辑接 N.I.A。
func resumeKind(h plugin.Host) string {
	var st struct {
		Recent []plugin.Job `json:"recent"`
	}
	if h.Call(context.Background(), []string{"run", "status"}).Decode(&st) != nil {
		return "hif"
	}
	sort.SliceStable(st.Recent, func(i, j int) bool { return st.Recent[i].StartedAt > st.Recent[j].StartedAt })
	for _, j := range st.Recent {
		switch j.Kind {
		case "hif", "hajime", "nia":
			return j.Kind
		}
	}
	return "hif"
}

// ---- 上下文 ----

func recent(ctx context.Context, h plugin.Host, cat *common.Catalog) string {
	var st struct {
		Current *plugin.Job  `json:"current"`
		Recent  []plugin.Job `json:"recent"`
	}
	if h.Call(ctx, []string{"run", "status"}).Decode(&st) != nil {
		return ""
	}
	jobs := st.Recent
	if len(jobs) == 0 {
		return ""
	}
	sort.SliceStable(jobs, func(i, j int) bool { return jobs[i].StartedAt > jobs[j].StartedAt })
	var b strings.Builder
	idolCount, modeCount := map[string]int{}, map[string]int{}
	var ids []string
	for _, j := range jobs {
		if id, _ := j.Params["idol"].(string); id != "" {
			if idolCount[id] == 0 {
				ids = append(ids, id)
			}
			idolCount[id]++
		}
		if modes := modeName(j.Kind); j.Kind == "hif" || j.Kind == "hajime" || j.Kind == "nia" || j.Kind == "tower" {
			modeCount[modes]++
		}
	}
	names := cat.Lookup(h, ids...)
	idolName := func(id string) string {
		if e := names[id]; e != nil {
			n := e.Name
			if i := strings.LastIndex(n, "】"); i >= 0 {
				n = n[i+len("】"):]
			}
			return strings.TrimSpace(n)
		}
		return id
	}
	for i, j := range jobs {
		if i >= 5 {
			break
		}
		line := time.Unix(int64(j.StartedAt), 0).Format("01-02 15:04") + " " + modeName(j.Kind)
		if id, _ := j.Params["idol"].(string); id != "" {
			line += " · " + idolName(id)
		}
		line += " · " + labels.State(j.State)
		b.WriteString(line + "\n")
	}
	b.WriteString("常用偶像：" + top(idolCount, idolName) + "\n")
	b.WriteString("常用模式：" + top(modeCount, func(s string) string { return s }))
	return b.String()
}

func top(m map[string]int, name func(string) string) string {
	type kv struct {
		k string
		n int
	}
	var l []kv
	for k, n := range m {
		l = append(l, kv{k, n})
	}
	sort.Slice(l, func(i, j int) bool { return l[i].n > l[j].n || (l[i].n == l[j].n && l[i].k < l[j].k) })
	var out []string
	for i, x := range l {
		if i >= 3 {
			break
		}
		out = append(out, fmt.Sprintf("%s（%d 局）", name(x.k), x.n))
	}
	if len(out) == 0 {
		return "—"
	}
	return strings.Join(out, "、")
}

// ---- 新对话页的引导卡 ----

func shortIdol(name string) string {
	if i := strings.LastIndex(name, "】"); i >= 0 {
		name = name[i+len("】"):]
	}
	return strings.TrimSpace(name)
}

func (s *state) loadRecent(h plugin.Host) {
	if s.recentLoading || (!s.recentAt.IsZero() && h.Now().Sub(s.recentAt) < time.Minute) {
		return
	}
	s.recentLoading = true
	h.Go(func() func() {
		var st struct {
			Recent []plugin.Job `json:"recent"`
		}
		_ = h.Call(context.Background(), []string{"run", "status"}).Decode(&st)
		return func() {
			s.recentLoading, s.recentAt = false, h.Now()
			sort.SliceStable(st.Recent, func(i, j int) bool { return st.Recent[i].StartedAt > st.Recent[j].StartedAt })
			s.recent = st.Recent
		}
	})
}

// starters 是「用某某再打一把某模式」（最近两局里不同的偶像 + 模式）和「领日常奖励」；没有最近几局时引导去开局面板。
func (s *state) starters(h plugin.Host, cat *common.Catalog) []plugin.Starter {
	s.loadRecent(h)
	var out []plugin.Starter
	seen := map[string]bool{}
	for _, j := range s.recent {
		if len(out) == 2 {
			break
		}
		id, _ := j.Params["idol"].(string)
		if id == "" || (j.Kind != "hajime" && j.Kind != "nia" && j.Kind != "hif" && j.Kind != "tower") || seen[id+j.Kind] {
			continue
		}
		e := cat.Get(h, id)
		if e == nil && j.Kind != "tower" {
			continue
		}
		// 偶像之路的参数是偶像名（不是卡编号），资料库里查不到：直接用名字，不放卡面（CodeRabbit #197）
		name, mode := id, modeName(j.Kind)
		if e != nil {
			name = shortIdol(e.Name)
		}
		// 重放不了的记录（刷回忆的局等）不占名额、不写 seen：同一偶像 + 模式更早的普通局照样能出（CodeRabbit #198）
		run := replay(j, name, mode)
		if run == nil {
			continue
		}
		seen[id+j.Kind] = true
		st := plugin.Starter{
			Label: mode + " · " + name,
			Sub:   "上次 " + time.Unix(int64(j.StartedAt), 0).Format("01-02") + " · " + labels.State(j.State),
			Say:   "用" + name + "打一把" + mode,
			Page:  run,
		}
		if e != nil {
			st.Art, st.Attr = cat.Sprite(h, e.Asset), e.Attr
		}
		out = append(out, st)
	}
	if len(out) == 0 {
		out = append(out, plugin.Starter{Label: "选择偶像开局", Sub: "选择模式、偶像与难度开始培育", Say: "/开局", Icon: kit.IcPlay})
	}
	out = append(out, plugin.Starter{Label: "领日常奖励", Sub: "活动费、礼物、工作、竞赛与商店（不花钻石）", Icon: kit.IcSparkles,
		Run: func(h plugin.Host) { h.RunArgs("领日常奖励", s.dailyArgv(h)) }})
	return out
}

// replay 是首页「用某某再打一把」：按上次那局的参数重新发起（照样出确认卡）。参数拼不出来时 nil（首页不出这一项）。
func replay(j plugin.Job, name, mode string) func(h plugin.Host) {
	params := map[string]any{}
	for k, v := range j.Params {
		params[k] = v
	}
	if f, _ := params["farm"].(string); f != "" {
		return nil // 刷回忆只能接着打（程序不选租借回忆），不能按上次参数新开一局（审查 #198 第 8 条）
	}
	if params["command"] == "resume" {
		// 续打的记录多半不带难度（续打不选难度）：改成 new 会按缺省开 REGULAR，不是上次那局的难度。
		// 参数不全就不出这一项，starters 去找更早的完整记录（CodeRabbit #198）
		if d, _ := params["difficulty"].(string); d == "" && hasDiffs(j.Kind) {
			return nil
		}
		params["command"] = "new" // 上次是接着打的：再打一把是开新的
	}
	// 续打时并进来的记录目录（resume_chain 的 trace）不带：run start 没有 --trace，新局自己建（CodeRabbit #138 / #197）
	delete(params, "trace")
	if idol, _ := params["idol"].(string); j.Kind == "tower" && strings.HasPrefix(idol, "i_card") {
		return nil // 旧的偶像之路记录存的是偶像卡编号：列表页按偶像名找，重放会停在列表页（CodeRabbit #197），首页不出这一项
	}
	argv := common.StartArgv(j.Kind, params)
	if len(argv) == 0 {
		return nil
	}
	return func(h plugin.Host) { h.RunArgs("用"+name+"再打一把"+mode, argv) }
}
