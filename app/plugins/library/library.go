// Package library 是内置的「资料库」插件：对话里的信息卡（按种类分模板）、支援卡 / 回忆 / 偶像卡 / 资料库搜索页、
// 扫描入口、账号和库存日期的上下文（设计稿 §5.3）。
package library

import (
	"context"
	"fmt"
	"strings"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/common"
)

var kindName = map[string]string{
	"supports": "支援卡", "memories": "回忆", "idols": "偶像卡", "affection": "好感度", "game_settings": "游戏设置",
	"formations": "编成位", "catalog": "资料库",
}

type listing struct {
	ScannedAt *string          `json:"scanned_at"`
	Items     []map[string]any `json:"items"`
	Hint      string           `json:"hint"`
	Slices    map[string]any   `json:"slices"` // 回忆的片覆盖（info memories，设计 5.8）
}

// sliceLine：回忆按片扫描的覆盖情况一句话（设计 5.8）；没有片数据时空串。
func sliceLine(sl map[string]any) string {
	if sl == nil {
		return ""
	}
	done, _ := sl["done"].(float64)
	total, _ := sl["total"].(float64)
	if total == 0 {
		return ""
	}
	out := fmt.Sprintf("分组覆盖：已全扫 %d/%d 组", int(done), int(total))
	if o, _ := sl["oldest"].(string); o != "" {
		out += " · 最旧 " + shortDate(o)
	}
	if p, _ := sl["pending"].([]any); len(p) > 0 {
		out += fmt.Sprintf(" · 待补 %d 组", len(p))
	}
	return out
}

type state struct {
	lists     map[string]*listing
	loading   map[string]bool
	errs      map[string]string
	query     string
	results   []map[string]any
	searched  string
	searching bool
	searchErr string   // 搜索出错（原来吞掉、说成「未找到」）
	route     string   // 上一帧画的是哪个标签
	pendingQ  string   // 搜索中又提交的词：这次搜完接着搜它
	sum       *summary // 概况：账号数值和三类库存（s.lists["_summary"] 是「读过了」的标记，任务结束删掉就重读）

	// grid 是设置「卡片显示：网格」时三类卡的搜索、筛选、页码（grid.go）
	grid gridState

	greet        string
	greetAt      time.Time
	greetLoading bool
}

// New 建资料库插件。
func New() *plugin.Plugin {
	s := &state{lists: map[string]*listing{}, loading: map[string]bool{}, errs: map[string]string{}}
	return &plugin.Plugin{
		ID:    "library",
		Name:  "资料库",
		Icon:  kit.IcBook,
		Tools: []string{"info summary", "info supports", "info memories", "info idols", "info affection", "info formations", "info game-settings", "catalog search", "catalog get", "catalog supports", "catalog sync"},
		Commands: []plugin.Command{
			{Name: "资料库", Hint: "查看支援卡、回忆与偶像卡"},
			{Name: "扫描", Hint: "扫描卡片、回忆与账号概况", Route: "scan"},
			// 设计 5.7 / D7：对话里「/全收集」发起一键全收集（同样出确认卡）
			{Name: "全收集", Hint: "按顺序扫描账号概况、偶像卡、支援卡、编成与回忆", Run: func(h plugin.Host) {
				h.RunArgs("一键全收集", []string{"run", "start", "collect-all"})
			}},
		},
		Chips: []plugin.Chip{{Label: "/扫描", Say: "/扫描"}, {Label: "/资料库", Say: "/资料库"}},
		Cards: map[string]plugin.CardView{
			"info":   func(c *ui.Context, h plugin.Host, card plugin.Card) { s.infoCard(c, h, card) },
			"choice": func(c *ui.Context, h plugin.Host, card plugin.Card) { choiceCard(c, h, card) },
		},
		Panel:     func(c *ui.Context, h plugin.Host, route string) { s.panel(c, h, route, false) },
		SidePanel: func(c *ui.Context, h plugin.Host, route string) { s.panel(c, h, route, true) },
		Greeting:  s.greeting,
		Checks:    s.checks,
		Starters: func(plugin.Host) []plugin.Starter {
			return []plugin.Starter{{Label: "查看 SSR 支援卡", Sub: "按属性、等级与突破汇总", Say: "我有哪些 SSR 支援卡？", Icon: kit.IcBook}}
		},
		ContextTitle: "账号和库存",
		Context:      func(ctx context.Context, h plugin.Host) string { return summaryContext(ctx, h) },
		OnJobEnd: func(_ plugin.Host, _ string, v *plugin.JobView) {
			// 扫描 / 检查 / 写编成结束：信息库刚更新，作废这几类的缓存，面板下次画时重读（11-25 Windows 实测：
			// 原来只在第一次打开时读，扫完要切走再切回来才看得到）。失败的也作废：可能写了一部分
			if v == nil || v.Job == nil {
				return
			}
			for _, kind := range jobListings[v.Job.Kind] {
				delete(s.lists, kind)
				delete(s.errs, kind)
			}
		},
	}
}

// jobListings 是每种任务结束后要重读的列表（_summary 是概况页）。
var jobListings = map[string][]string{
	"scan-supports":   {"supports", "_summary"},
	"scan-memories":   {"memories", "_summary"},
	"scan-idols":      {"idols", "_summary"},
	"scan-account":    {"_summary"},
	"scan-formations": {"formations", "_summary"},
	"check-settings":  {"game_settings", "_summary"},
	"write-formation": {"formations", "_summary"},
	"collect-all":     {"supports", "memories", "idols", "formations", "game_settings", "_summary"}, // 一键全收集结束：概况和各列表都重读（#274 审查）
}

func str(m map[string]any, k string) string {
	switch v := m[k].(type) {
	case string:
		return v
	case float64:
		return fmt.Sprint(int64(v))
	case int:
		return fmt.Sprint(v)
	}
	return ""
}

func shortDate(s string) string {
	if len(s) >= 10 {
		return s[5:10]
	}
	return s
}

// ---- 对话里的信息卡 ----

func (s *state) infoCard(c *ui.Context, h plugin.Host, card plugin.Card) {
	kind, _ := card["kind"].(string)
	title, _ := card["title"].(string)
	if title == "" {
		title = kindName[kind]
	}
	items := toItems(card["items"])
	scanned, _ := card["scannedAt"].(string)
	hint, _ := card["hint"].(string)
	kit.Card(c).MaxWidth(620).Children(func() {
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
			ui.Text(c, title).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
			meta := fmt.Sprintf("共 %d 条", len(items))
			if scanned != "" {
				meta += " · 上次扫描 " + shortDate(scanned)
			}
			ui.Text(c, meta).FontSize(kit.FNote).TextColor(kit.Ink3)
			ui.Spacer(c)
			ui.Text(c, "资料库").FontSize(kit.FTag).TextColor(kit.Ink3)
		})
		if sl, _ := card["slices"].(map[string]any); sliceLine(sl) != "" {
			kit.Note(c, sliceLine(sl))
		}
		if len(items) == 0 {
			kit.Note(c, or(hint, "暂无匹配结果"))
			return
		}
		shown := items
		if len(shown) > 6 {
			shown = shown[:6]
		}
		for _, it := range shown {
			s.row(c, h, kind, it)
		}
		if len(items) > len(shown) {
			if kit.Ghost(c.Key("all-"+kind), fmt.Sprintf("查看全部 %d 条 ›", len(items))).Clicked() {
				h.OpenPanel("library", kind)
			}
		}
	})
}

// choiceCard 是 agent 请玩家挑偶像卡的选择卡（11-25 review）：每项是卡面 + 卡名 + 稀有度 / 流派，点一下就以玩家身份回一句。
func choiceCard(c *ui.Context, h plugin.Host, card plugin.Card) {
	q, _ := card["question"].(string)
	picked, _ := card["picked"].(string)
	done := card["status"] == "picked"
	busy := !done && h.Busy() // 助手还在回复：这时点选会被丢掉（CodeRabbit #79）
	kit.Card(c).MaxWidth(620).Children(func() {
		ui.Text(c, or(q, "选一张偶像卡")).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
		ui.Row(c).Gap(kit.S3).Wrap().Children(func() {
			for _, it := range toItems(card["options"]) {
				id := str(it, "id")
				name, title, chara, rarity, plan, art := idolLabel(h, it)
				unknown := name == id // 卡名还没查到：不给看编号、不让选（CodeRabbit #79）
				if unknown {
					name, chara, title = "加载中", "加载中…", ""
				}
				sel := picked == id
				b := ui.ButtonBase(c).Key("pick-"+id).Label("选"+name).Width(132).Padding(kit.S3).Radius(kit.R12).
					Background(kit.CardBg).Border(kit.Hair, kit.Line).Disabled(done || busy || unknown)
				switch {
				case sel:
					b = b.Background(kit.BrandT).Border(1.5, kit.Brand)
				case done:
					b = b.Opacity(0.5)
				case b.Hovered():
					b = b.Background(kit.Surface2).Border(1, kit.Warn)
				}
				if b.Children(func() {
					ui.Column(c).Gap(kit.S1).AlignItems(ui.Center).Children(func() {
						kit.Thumb(c, art, 72, 72, 12)
						ui.Text(c, chara).FontSize(kit.FNote).FontWeight(600).TextColor(kit.Ink).MaxLines(1).Ellipsis("…")
						if title != "" {
							ui.Text(c, "【"+title+"】").FontSize(kit.FTag).TextColor(kit.Ink2).MaxLines(2).Ellipsis("…")
						}
						ui.Row(c).Gap(kit.S2).Children(func() {
							if rarity != "" {
								ui.Text(c, rarity).FontSize(kit.FMicro).FontWeight(700).TextColor(kit.InkOf(rarityColor(rarity)))
							}
							if plan != "" {
								ui.Text(c, planName(plan)).FontSize(kit.FMicro).TextColor(kit.Ink3)
							}
						})
					})
				}).Clicked() && !done && !busy && !unknown {
					card["status"], card["picked"] = "picked", id
					h.Ask("用" + name) // 只写卡名，不给玩家看编号；agent 按卡名查编号
				}
			}
		})
		if done {
			kit.Note(c, "已选择，准备继续。")
		} else if busy {
			kit.Note(c, "请等待当前回复完成。")
		}
	})
}

// idolLabel 是偶像卡的显示名：卡里带了就用卡里的，没带（只有编号）就按编号查资料库。
func idolLabel(h plugin.Host, it map[string]any) (name, title, chara, rarity, plan, art string) {
	id := str(it, "id")
	name, title, chara, rarity, plan = str(it, "name"), str(it, "title"), str(it, "idol"), str(it, "rarity"), str(it, "plan")
	if e := common.Shared.Get(h, id); e != nil {
		art = common.Shared.Sprite(h, e.Asset)
		if name == "" {
			name = e.Name
		}
		if rarity == "" {
			rarity = e.Rarity
		}
	}
	if name == "" {
		name = id
	}
	if chara == "" {
		chara = name
	}
	if !strings.HasPrefix(name, "【") && title != "" {
		name = "【" + title + "】" + chara
	}
	return
}

func or(s, d string) string {
	if s == "" {
		return d
	}
	return s
}

func toItems(v any) []map[string]any {
	switch l := v.(type) {
	case []map[string]any:
		return l
	case []any:
		out := make([]map[string]any, 0, len(l))
		for _, x := range l {
			if m, ok := x.(map[string]any); ok {
				out = append(out, m)
			}
		}
		return out
	}
	return nil
}

// row 按种类画一行：偶像卡用偶像模板（不是支援卡的「Lv / 突破」）。
func (s *state) row(c *ui.Context, h plugin.Host, kind string, it map[string]any) {
	switch kind {
	case "idols":
		idolRow(c, h, it)
	case "supports":
		supportRow(c, h, it)
	case "memories":
		memoryRow(c, h, it)
	case "game_settings":
		settingRow(c, it)
	case "formations":
		formationRow(c, it)
	default:
		var parts []string
		for k, v := range it {
			parts = append(parts, fmt.Sprintf("%s：%v", k, v))
		}
		ui.Text(c, strings.Join(parts, "  ")).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
	}
}

// formationRow 是编成位一行：「回忆 18 号　空」/「支援卡 3 号　5 格」（原来走默认分支，字段原样堆在一起、顺序还随机）。
func formationRow(c *ui.Context, it map[string]any) {
	kind := map[string]string{"support": "支援卡", "memory": "回忆"}[str(it, "kind")]
	if kind == "" {
		kind = str(it, "kind")
	}
	filled := str(it, "filled")
	state, color := filled+" 格", kit.Ink2
	if filled == "0" {
		state, color = "空", kit.Good
	}
	// N345：一键全收集 1–17 号 7 天读一次：这次没刷新、沿用上次读数的行写上哪天读的（不一定还是这样）
	if carried, _ := it["carried"].(bool); carried {
		if at := str(it, "read_at"); len(at) >= 10 {
			state += "（" + at[5:10] + " 读）"
		}
		color = kit.Ink2
	}
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S0, 0).Children(func() {
		name := kind + " " + str(it, "set") + " 号"
		// 一键全收集读所有已开放的模式（低等级账号设计）：写上是哪个模式，三份同号的编成位才分得清
		if m := map[string]string{"hajime": "初", "nia": "N.I.A", "hif": "H.I.F"}[str(it, "mode")]; m != "" {
			name = m + " " + name
		}
		ui.Text(c, name).FontSize(kit.FSmall).TextColor(kit.Ink)
		ui.Spacer(c)
		ui.Text(c, state).FontSize(kit.FNote).FontWeight(600).TextColor(kit.InkOf(color))
	})
}

func rarityColor(r string) ui.Color {
	switch r {
	case "SSR":
		return kit.Brand
	case "SR":
		return kit.Da
	}
	return kit.Ink3
}

func idolRow(c *ui.Context, h plugin.Host, it map[string]any) {
	id := str(it, "id")
	art := ""
	if e := common.Shared.Get(h, id); e != nil {
		art = common.Shared.Sprite(h, e.Asset)
	}
	chara, title := str(it, "idol"), str(it, "title")
	if chara == "" {
		chara = str(it, "name")
	}
	// 用资料库的中文名（「【卡名】偶像名」）；查不到用扫描读到的日文
	if t, ch := common.SplitIdolName(common.Shared.Name(h, id, "")); ch != "" {
		chara, title = ch, t
	}
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S1, 0).Children(func() {
		kit.Thumb(c, art, 40, 40, 9)
		ui.Column(c).Gap(kit.S0).Shrink(1).Children(func() {
			ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
				ui.Text(c, chara).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
				if r := str(it, "rarity"); r != "" {
					ui.Text(c, r).FontSize(kit.FMicro).FontWeight(700).TextColor(kit.InkOf(rarityColor(r)))
				}
			})
			if title != "" {
				ui.Text(c, "【"+title+"】").FontSize(kit.FNote).TextColor(kit.Ink3).MaxLines(1).Ellipsis("…")
			}
		})
		ui.Spacer(c)
		if p := str(it, "plan"); p != "" {
			ui.Text(c, planName(p)).FontSize(kit.FLabel).TextColor(kit.Ink2).Padding(kit.S0, kit.S3).Radius(99).Border(kit.Hair, kit.Line)
		}
	})
}

func planName(p string) string {
	switch strings.ToLower(p) {
	case "sense":
		return "感性"
	case "logic":
		return "理性"
	case "anomaly":
		return "非凡"
	}
	return p
}

func supportRow(c *ui.Context, h plugin.Host, it map[string]any) {
	id := str(it, "id")
	art := common.Shared.Sprite(h, "support-"+id)
	e := common.Shared.Get(h, id)
	ja := str(it, "name")
	name := or(ja, "未识别")
	if e != nil && e.Name != "" {
		name = e.Name // 资料库的中文名（11-22：资源站的信息用上，先加中文）；日文原名跟在后面
	}
	meta := strings.TrimSpace(str(it, "rarity"))
	if lv := str(it, "level"); lv != "" {
		meta += " Lv" + lv
	}
	if b := str(it, "breaks"); b != "" {
		meta += " · 突破 " + b
	}
	row := ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S1, 0)
	if id != "" {
		row = row.Tooltip(common.Tip(e, common.Both(name, ja), strings.TrimSpace(meta)))
	}
	row.Children(func() {
		kit.Thumb(c, art, 36, 36, 8)
		ui.Box(c).Size(7, 7).Radius(4).Background(kit.AttrColor(str(it, "attr"))).Shrink(0)
		ui.Text(c, name).FontSize(kit.FSmall).TextColor(kit.Ink).MaxLines(1).Ellipsis("…").Shrink(1)
		if ja != "" && ja != name {
			ui.Text(c, ja).FontSize(kit.FLabel).TextColor(kit.Ink3).MaxLines(1).Ellipsis("…").Shrink(2)
		}
		ui.Spacer(c)
		ui.Text(c, strings.TrimSpace(meta)).FontSize(kit.FLabel).TextColor(kit.Ink2).SingleLine()
	})
}

func memoryRow(c *ui.Context, h plugin.Host, it map[string]any) {
	st, _ := it["stats"].(map[string]any)
	num := func(k string) string {
		if v, ok := st[k].(float64); ok {
			return fmt.Sprint(int64(v))
		}
		return "?"
	}
	id := str(it, "card_id")
	ja := str(it, "card")
	name := or(ja, "未识别")
	art := ""
	e := common.Shared.Get(h, id)
	if e != nil {
		if e.Name != "" {
			name = e.Name
		}
		art = common.Shared.Sprite(h, e.Asset)
	}
	stats := "Vo " + num("Vo") + " · Da " + num("Da") + " · Vi " + num("Vi")
	timing := or(labels.Timing(str(it, "timing")), "?")
	row := ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S1, 0)
	if id != "" {
		row = row.Tooltip(common.Tip(e, common.Both(name, ja), "用在："+timing, stats))
	}
	row.Children(func() {
		kit.Thumb(c, art, 36, 36, 8)
		ui.Text(c, name).FontSize(kit.FSmall).TextColor(kit.Ink).MaxLines(1).Ellipsis("…").Shrink(1)
		if ja != "" && ja != name {
			ui.Text(c, ja).FontSize(kit.FLabel).TextColor(kit.Ink3).MaxLines(1).Ellipsis("…").Shrink(2)
		}
		ui.Spacer(c)
		ui.Text(c, stats).FontSize(kit.FLabel).TextColor(kit.Ink2).SingleLine()
		ui.Text(c, timing).FontSize(kit.FTag).TextColor(kit.Ink2).Padding(kit.S0, kit.S2).Radius(5).Background(kit.Surface2).Shrink(0)
	})
}

// settingWrong：读到了、但不是要的状态（want 缺省按要 ON；want 为 null 表示不管）。
func settingWrong(it map[string]any) bool {
	state := str(it, "state")
	if state == "" {
		return false
	}
	want, has := it["want"]
	if !has {
		return state != "ON"
	}
	w, _ := want.(string)
	return w != "" && w != state
}

func settingRow(c *ui.Context, it map[string]any) {
	state := str(it, "state")
	col, text := kit.Ink3, "未读取"
	if state != "" {
		col, text = kit.Good, state
		if settingWrong(it) {
			col = kit.Bad
		}
	}
	ui.Row(c).Padding(kit.S1, 0).Children(func() {
		ui.Text(c, str(it, "item")).FontSize(kit.FSmall).TextColor(kit.Ink)
		ui.Spacer(c)
		ui.Text(c, text).FontSize(kit.FNote).FontWeight(700).TextColor(kit.InkOf(col))
	})
}

// ---- 面板 ----

func (s *state) load(h plugin.Host, kind string, force bool) *listing {
	if l, ok := s.lists[kind]; ok && !force {
		return l
	}
	if s.loading[kind] || (!force && s.errs[kind] != "") { // 读出错后不每帧重读，等「重试」（force）
		return s.lists[kind]
	}
	s.loading[kind] = true
	h.Go(func() func() {
		var l listing
		err := h.Call(context.Background(), []string{"info", strings.ReplaceAll(kind, "_", "-")}).Decode(&l)
		return func() {
			delete(s.loading, kind)
			if err != nil {
				s.errs[kind] = err.Error()
				return
			}
			delete(s.errs, kind)
			s.lists[kind] = &l
		}
	})
	return s.lists[kind]
}

func (s *state) tabs(c *ui.Context, h plugin.Host, route string) {
	ui.Row(c).Gap(kit.S2).Wrap().Children(func() {
		for _, t := range [][2]string{{"", "概况"}, {"supports", "支援卡"}, {"memories", "回忆"}, {"idols", "偶像卡"}, {"search", "搜索"}, {"scan", "扫描"}} {
			b := ui.Button(c, t[1]).Key("tab-"+t[0]).FontSize(kit.FNote).Padding(kit.S1, kit.S3).Radius(99)
			if t[0] == route {
				b = b.Background(kit.BrandT).TextColor(kit.WarnInk).Border(kit.Hair, kit.Warn)
			} else {
				b = b.Background(kit.CardBg).TextColor(kit.Ink2).Border(kit.Hair, kit.Line)
			}
			if b.Clicked() {
				h.OpenPanel("library", t[0])
			}
		}
	})
}

// panel 画资料库的一页；side 是对话右侧的窄面板（卡片不按网格画）。
func (s *state) panel(c *ui.Context, h plugin.Host, route string, side bool) {
	if route != s.route { // 换了标签 / 重新打开：这一页上次的读取错误作废，再读一次（CLI 第一次没就绪时不会一直卡在错误，#274 审查）
		s.route = route
		key := route
		if key == "" {
			key = "_summary"
		}
		delete(s.errs, key)
	}
	s.tabs(c, h, route)
	switch route {
	case "supports", "memories", "idols", "affection", "game_settings", "formations":
		s.listPanel(c, h, route, side)
	case "scan":
		s.scanPanel(c, h)
	case "search":
		s.searchPanel(c, h)
	default:
		s.overview(c, h)
	}
}

func (s *state) listPanel(c *ui.Context, h plugin.Host, kind string, side bool) {
	l := s.load(h, kind, false)
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
		meta := "读取中…"
		if l == nil && s.errs[kind] != "" {
			meta = "读取失败" // 和下面的出错块一致（#274 审查）
		}
		if l != nil {
			meta = fmt.Sprintf("共 %d 条", len(l.Items))
			if l.ScannedAt != nil {
				meta += " · 上次扫描 " + shortDate(*l.ScannedAt)
			}
		}
		ui.Text(c, kindName[kind]).FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink)
		ui.Text(c, meta).FontSize(kit.FNote).TextColor(kit.Ink3)
		ui.Spacer(c)
		if kit.Ghost(c.Key("reload-"+kind), "刷新").Clicked() {
			s.grid.loaded = false // 支援卡资料、筛选图标也重读
			s.load(h, kind, true)
		}
	})
	if e := s.errs[kind]; e != "" { // 读不到：写原因、给重试（11-30 critique：原来只有一行红字）
		kit.Callout(c, "list-err-"+kind, kit.CalloutBad, "读不到"+kindName[kind], e, false, kit.Act{Label: "重试", Do: func() {
			delete(s.errs, kind)
			s.load(h, kind, true)
		}})
	}
	if l == nil {
		if s.loading[kind] {
			kit.Loading(c, "正在读"+kindName[kind]+"…")
		}
		return
	}
	if line := sliceLine(l.Slices); line != "" {
		kit.Note(c, line)
	}
	if len(l.Items) == 0 { // 空：说为什么、给下一步的按钮（11-30 critique：原来一句灰字让人去别的标签）
		panel, route, label := "library", "scan", "去扫描"
		if kind == "formations" {
			panel, route, label = "plan", "", "去编成方案页读取"
		}
		kit.EmptyState(c, "list-empty-"+kind, "还没有"+kindName[kind]+"的记录",
			or(l.Hint, "助手要先读一遍游戏画面，才知道你有哪些"+kindName[kind]+"。游戏要停在首页。"),
			kit.Act{Label: label, Do: func() { h.OpenPanel(panel, route) }})
		return
	}
	if kind == "game_settings" {
		s.settingsFix(c, h, l.Items)
	}
	if gridKinds[kind] && common.Grid() {
		s.cards(c, h, kind, l.Items, side)
		return
	}
	s.listRows(c, h, kind, l.Items)
}

// listRows 是一行一张的列表。
func (s *state) listRows(c *ui.Context, h plugin.Host, kind string, items []map[string]any) {
	ui.Column(c).Gap(0).Children(func() {
		for i, it := range items {
			ui.Column(c).Key(fmt.Sprintf("%s-%d", kind, i)).BorderColor(kit.Line).BorderWidth(0, 0, kit.Hair, 0).Padding(kit.S0, 0).Children(func() {
				s.row(c, h, kind, it)
			})
		}
	})
}

// settingsFix：有不对的开关时给「一键改好」（D3）：确认后打开 メニュー → 設定 → プロデュース，只动这 5 个开关，改完回读核对。
func (s *state) settingsFix(c *ui.Context, h plugin.Host, items []map[string]any) {
	var wrong []string
	for _, it := range items {
		if settingWrong(it) {
			wrong = append(wrong, str(it, "item"))
		}
	}
	if len(wrong) == 0 {
		return
	}
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S2, 0).Children(func() {
		kit.Note(c, fmt.Sprintf("%d 项未开启（%s），可能影响自动跳过。游戏停在首页时可自动修正。", len(wrong), strings.Join(wrong, "、"))).Shrink(1)
		ui.Spacer(c)
		if kit.Primary(c, "一键修正").Key("settings-fix").Label("一键修正").Clicked() {
			h.RunArgs("修正游戏设置", []string{"run", "start", "check-settings", "--fix"})
		}
	})
}

var scanVerb = map[string]string{"scan-supports": "扫支援卡", "scan-memories": "扫回忆", "scan-idols": "扫偶像卡", "scan-account": "读数值", "check-settings": "检查"}

// lastScan 是扫描页每行的「上次 11-29 扫过（3 天前）」（概况读到过才有）。
func (s *state) lastScan(job string) string {
	kind := map[string]string{"scan-supports": "supports", "scan-memories": "memories", "scan-idols": "idols"}[job]
	if kind == "" || s.sum == nil {
		return ""
	}
	if info, ok := s.sum.Kinds[kind]; ok && info.ScannedAt != nil {
		return "上次 " + shortDate(*info.ScannedAt) + " 扫过"
	}
	return "还没扫过"
}

var scans = [][3]string{
	{"scan-supports", "扫描支援卡", "读取支援卡等级与突破"},
	{"scan-memories", "扫描回忆", "读取技能卡、属性与能力（开启增量扫描时仅补扫新增；「全读回忆」12 组全部重读）"},
	{"scan-idols", "扫描偶像卡", "读取已持有偶像卡"},
	{"scan-account", "读取首页数值", "读取 PLv、AP 与钻石"},
	{"check-settings", "检查游戏设置", "检查快进与跳过演出等开关"},
}

func (s *state) scanPanel(c *ui.Context, h plugin.Host) {
	s.loadSum(h)                             // 每行写上次哪天扫过
	live := h.LiveJob() != "" || h.Pending() // 点了到任务真正开始之间也算（#274 复核：原来还能再点，服务器会拒）
	kit.Note(c, "扫描只读游戏画面，不改数据。开始前让游戏停在首页。")
	if live { // 点不了要写原因（改后 critique P1）
		kit.Note(c, "有任务在跑或在等你确认：先处理完（确认或取消），再扫描。")
	}
	// 设计 5.7：一键全收集（首页数值 → 偶像卡 → 支援卡 → 编成 → 回忆），放在最上面。
	// 回忆缺省增量补扫，距上次完整全读超过 7 天的组全读（N344）；要全部重读点下面的「全读回忆」
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S3, 0).BorderColor(kit.Line).BorderWidth(0, 0, kit.Hair, 0).Children(func() {
		ui.Column(c).Gap(kit.S0).Shrink(1).Children(func() {
			ui.Text(c, "一键全收集").FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
			kit.Note(c, "按顺序扫描首页数值、偶像卡、支援卡、编成与回忆（回忆只补扫新增，超过 7 天没全读的组全读；支持中途停止并保留已扫结果）。")
		})
		ui.Spacer(c)
		if kit.PrimaryOff(c, "一键全收集", live).Key("scan-collect-all").Label("一键全收集").Clicked() && !live {
			h.RunArgs("一键全收集", []string{"run", "start", "collect-all"})
		}
	})
	for _, sc := range scans {
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S3, 0).BorderColor(kit.Line).BorderWidth(0, 0, kit.Hair, 0).Children(func() {
			ui.Column(c).Gap(kit.S0).Shrink(1).Children(func() {
				ui.Text(c, sc[1]).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
				note := sc[2]
				if when := s.lastScan(sc[0]); when != "" {
					note += "。" + when
				}
				kit.Note(c, note)
			})
			ui.Spacer(c)
			// 按钮写做什么（改后 critique P1：原来五个都叫「开始扫描」）
			if sc[0] == "scan-memories" { // N344：手动全读，12 组全部重读（不跳过 12 小时内刚读完的组）
				if kit.Secondary(c, "全读回忆").Key("scan-memories-full").Label("全读回忆").Disabled(live).Clicked() && !live {
					h.RunArgs("全读回忆", []string{"run", "start", "scan-memories", "--full"})
				}
			}
			if kit.Secondary(c, scanVerb[sc[0]]).Key("scan-"+sc[0]).Label(sc[1]).Disabled(live).Clicked() && !live {
				h.RunArgs(sc[1], []string{"run", "start", sc[0]})
			}
		})
	}
}

func (s *state) searchPanel(c *ui.Context, h plugin.Host) {
	kit.Note(c, "搜的是游戏里的全部卡（不只是你有的），按卡名或效果。")
	submit := false
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
		in := ui.SearchField(c, &s.query).Placeholder("搜索卡名或效果，如 好调、尤里卡").Grow(1)
		submit = in.Submitted()
		if kit.Secondary(c, "搜索").Key("search-go").Label("开始搜索").Disabled(s.searching || strings.TrimSpace(s.query) == "").Clicked() {
			submit = true
		}
	})
	if submit && strings.TrimSpace(s.query) != "" {
		if s.searching { // 搜索中又提交：记下，这次搜完接着搜（#274 审查：原来静默丢掉）
			s.pendingQ = strings.TrimSpace(s.query)
		} else {
			s.search(h, strings.TrimSpace(s.query))
		}
	}
	switch {
	case s.searching:
		kit.Loading(c, "正在搜「"+s.searched+"」…")
		if s.pendingQ != "" && s.pendingQ != s.searched {
			kit.Note(c, "搜完接着搜「"+s.pendingQ+"」")
		}
		return // 搜索中不画上一次的结果（#274 审查）
	case s.searchErr != "":
		kit.Callout(c, "search-err", kit.CalloutBad, "搜索出错", s.searchErr, false, kit.Act{Label: "去更新资料库", Do: func() { h.OpenPanel("settings", "env") }})
	case s.searched != "" && len(s.results) == 0:
		kit.Note(c, "没找到「"+s.searched+"」。资料库没同步的话，先到「设置 → 运行环境」更新。")
	}
	for i, it := range s.results {
		ui.Column(c).Key(fmt.Sprintf("res-%d", i)).Gap(kit.S0).Padding(kit.S2, 0).BorderColor(kit.Line).BorderWidth(0, 0, kit.Hair, 0).Children(func() {
			ui.Row(c).Gap(kit.S2).Children(func() {
				ui.Text(c, str(it, "name")).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
				ui.Text(c, kindName[str(it, "kind")]).FontSize(kit.FTag).TextColor(kit.Ink3)
			})
			if t := str(it, "text"); t != "" {
				ui.Text(c, t).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
			}
		})
	}
}

// search 搜一个词；搜完如果搜索中又提交过新词，接着搜它。
func (s *state) search(h plugin.Host, q string) {
	s.searched, s.searching, s.searchErr, s.results, s.pendingQ = q, true, "", nil, ""
	h.Go(func() func() {
		var d struct {
			Items []map[string]any `json:"items"`
		}
		err := h.Call(context.Background(), []string{"catalog", "search", q, "--lang", "zh"}).Decode(&d)
		return func() {
			s.searching, s.results = false, d.Items
			if err != nil { // 出错不说成「未找到」（11-30 critique）
				s.results, s.searchErr = nil, err.Error()
			}
			if next := s.pendingQ; next != "" && next != q {
				s.search(h, next)
			}
		}
	})
}

type summary struct {
	Account *struct {
		PLv   *int `json:"plv"`
		AP    *int `json:"ap"`
		APMax *int `json:"ap_max"`
		Jewel *int `json:"jewel"`
	} `json:"account"`
	Kinds map[string]struct {
		Count     int     `json:"count"`
		ScannedAt *string `json:"scanned_at"`
	} `json:"kinds"`
}

// overview 是资料库概况：账号数值一行 + 三类库存各一行（点进列表）；库存全空时给扫描按钮（11-30 critique：原来两行字、没有下一步）。
// loadSum 读概况（账号数值和三类库存扫到哪天）；读过、在读、出过错（等重试）都不再读。
func (s *state) loadSum(h plugin.Host) {
	if s.lists["_summary"] == nil && !s.loading["_summary"] && s.errs["_summary"] == "" {
		s.loading["_summary"] = true
		h.Go(func() func() {
			var d summary
			err := h.Call(context.Background(), []string{"info", "summary"}).Decode(&d)
			return func() {
				delete(s.loading, "_summary")
				if err != nil {
					s.errs["_summary"] = err.Error()
					return
				}
				delete(s.errs, "_summary")
				s.sum, s.lists["_summary"] = &d, &listing{}
			}
		})
	}
}

func (s *state) overview(c *ui.Context, h plugin.Host) {
	s.loadSum(h)
	if e := s.errs["_summary"]; e != "" {
		kit.Callout(c, "summary-err", kit.CalloutBad, "读不到库存", e, false, kit.Act{Label: "重试", Do: func() { delete(s.errs, "_summary") }})
		return
	}
	d := s.sum
	if d == nil { // 第一次读：转圈；扫描结束后的重读先照旧显示上一份
		if s.loading["_summary"] {
			kit.Loading(c, "正在读库存…")
		}
		return
	}
	if line := accountLine(d); line != "" {
		kit.Note(c, line)
	}
	scanned := 0
	for _, k := range []string{"supports", "memories", "idols"} {
		if info, ok := d.Kinds[k]; ok && info.ScannedAt != nil {
			scanned++
		}
	}
	if scanned == 0 {
		reason := "助手要先读一遍游戏画面，才知道你有哪些卡。游戏要停在首页；全读一遍约 30 分钟，可以中途停下。"
		if h.LiveJob() != "" || h.Pending() { // 有任务在跑 / 在等确认：不给「一键全收集」，写原因（#274 复核、#278 CodeRabbit）
			kit.EmptyState(c, "summary-empty", "库存还是空的", reason+"\n有任务在跑或在等你确认：先处理完（确认或取消），再全收集。",
				kit.Act{Label: "去扫描页挑几项", Do: func() { h.OpenPanel("library", "scan") }})
			return
		}
		kit.EmptyState(c, "summary-empty", "库存还是空的", reason,
			kit.Act{Label: "一键全收集", Do: func() { h.RunArgs("一键全收集", []string{"run", "start", "collect-all"}) }},
			kit.Act{Label: "去扫描页挑几项", Do: func() { h.OpenPanel("library", "scan") }})
		return
	}
	ui.Column(c).Gap(kit.S1).Children(func() {
		for _, k := range []string{"supports", "memories", "idols"} {
			info, ok := d.Kinds[k]
			value, route := "没扫描过 · 去扫描", "scan"
			if ok && info.ScannedAt != nil {
				value, route = fmt.Sprintf("%d 张 · %s 扫过%s", info.Count, shortDate(*info.ScannedAt), ago(h, *info.ScannedAt)), k
			}
			if kit.RowButton(c, "summary-"+k, kindName[k]+"："+value, false).Padding(kit.S3, kit.S3).Children(func() {
				ui.Text(c, kindName[k]).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).Width(64).Shrink(0)
				ui.Text(c, value).FontSize(kit.FSmall).TextColor(kit.Ink2).Grow(1).Shrink(1).SingleLine().Ellipsis("…")
				ui.Icon(c, kit.IcChevronRight).FontSize(kit.IconS).TextColor(kit.Ink3).Shrink(0)
			}).Clicked() {
				h.OpenPanel("library", route)
			}
		}
	})
}

// ago 是「（3 天前）」；一周以上写「（12 天前，可以重扫了）」（改后 critique P1：只写日期看不出旧没旧）。读不出日期时为空。
func ago(h plugin.Host, scanned string) string {
	t, err := time.ParseInLocation("2006-01-02 15:04:05", scanned, h.Now().Location())
	if err != nil {
		return ""
	}
	y, m, d := h.Now().Date()
	days := int(time.Date(y, m, d, 0, 0, 0, 0, h.Now().Location()).Sub(time.Date(t.Year(), t.Month(), t.Day(), 0, 0, 0, 0, t.Location())).Hours() / 24)
	switch {
	case days <= 0:
		return "（今天）"
	case days == 1:
		return "（昨天）"
	case days >= 7:
		return fmt.Sprintf("（%d 天前，可以重扫了）", days)
	}
	return fmt.Sprintf("（%d 天前）", days)
}

// accountLine 是首页数值一行（「PLv 52 · AP 120/150」），没读过时说一声。
func accountLine(d *summary) string {
	a := d.Account
	if a == nil {
		return "首页数值还没读过（扫描页「读取首页数值」）。"
	}
	var parts []string
	if a.PLv != nil {
		parts = append(parts, fmt.Sprintf("PLv %d", *a.PLv))
	}
	if a.AP != nil {
		ap := fmt.Sprintf("AP %d", *a.AP)
		if a.APMax != nil {
			ap += fmt.Sprintf("/%d", *a.APMax)
		}
		parts = append(parts, ap)
	}
	return strings.Join(parts, " · ")
}

// summaryContext 是账号数值和每类库存扫到哪天。
func summaryContext(ctx context.Context, h plugin.Host) string {
	var d summary
	if h.Call(ctx, []string{"info", "summary"}).Decode(&d) != nil {
		return ""
	}
	var b strings.Builder
	if a := d.Account; a != nil {
		var parts []string
		if a.PLv != nil {
			parts = append(parts, fmt.Sprintf("PLv %d", *a.PLv))
		}
		if a.AP != nil {
			ap := fmt.Sprintf("AP %d", *a.AP)
			if a.APMax != nil {
				ap += fmt.Sprintf("/%d", *a.APMax)
			}
			parts = append(parts, ap)
		}
		if len(parts) > 0 {
			b.WriteString(strings.Join(parts, " · ") + "\n")
		}
	} else {
		b.WriteString("首页数值没读过。\n")
	}
	var parts []string
	for _, k := range []string{"supports", "memories", "idols"} {
		info, ok := d.Kinds[k]
		switch {
		case !ok || info.ScannedAt == nil:
			parts = append(parts, kindName[k]+"没扫描过")
		default:
			parts = append(parts, fmt.Sprintf("%s %d 张（%s 扫过）", kindName[k], info.Count, shortDate(*info.ScannedAt)))
		}
	}
	b.WriteString(strings.Join(parts, "；"))
	return b.String()
}

// checks 是报给首页的「库存」（N70，g1r7 23:40：第一次扫描失败后「再试一次」只在几秒的提示条上，首页没有「去扫描」，
// 小白要自己找到 资料库 → 扫描）。有没扫过的类就写哪几类、给「去扫描」；可以先跳过（不挡开始），排在准备状态最后。
// 三类都扫过、概况还没读回来、读不到时不报（不知道的事不说「没扫」）。
func (s *state) checks(h plugin.Host) []plugin.Check {
	s.loadSum(h)
	if s.sum == nil {
		return nil
	}
	var missing []string
	for _, k := range []string{"supports", "memories", "idols"} {
		if info, ok := s.sum.Kinds[k]; !ok || info.ScannedAt == nil {
			missing = append(missing, kindName[k])
		}
	}
	if len(missing) == 0 {
		return nil
	}
	value := strings.Join(missing, "、") + "还没扫过"
	if len(missing) == 3 {
		value = "还没扫过，助手还不知道你有哪些卡"
	}
	return []plugin.Check{{Name: "库存", Value: value, Option: true, Last: true, Fix: "去扫描",
		Run: func(h plugin.Host) { h.OpenPanel("library", "scan") }}}
}

// greeting 是新对话页问候语下面的「PLv 52 · AP 120/150」（一分钟读一次首页数值）。
func (s *state) greeting(h plugin.Host) string {
	if !s.greetLoading && (s.greetAt.IsZero() || h.Now().Sub(s.greetAt) > time.Minute) {
		s.greetLoading = true
		h.Go(func() func() {
			var d summary
			err := h.Call(context.Background(), []string{"info", "summary"}).Decode(&d)
			return func() {
				s.greetLoading, s.greetAt = false, h.Now()
				if err != nil || d.Account == nil {
					return
				}
				var parts []string
				if d.Account.PLv != nil {
					parts = append(parts, fmt.Sprintf("PLv %d", *d.Account.PLv))
				}
				if d.Account.AP != nil {
					ap := fmt.Sprintf("AP %d", *d.Account.AP)
					if d.Account.APMax != nil {
						ap += fmt.Sprintf("/%d", *d.Account.APMax)
					}
					parts = append(parts, ap)
				}
				s.greet = strings.Join(parts, " · ")
			}
		})
	}
	return s.greet
}
