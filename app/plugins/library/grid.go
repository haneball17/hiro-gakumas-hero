package library

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/common"
)

// 资料库网格（设置「卡片显示：网格」）：偶像卡、支援卡、回忆三类在页面里按网格画，带搜索、筛选、翻页；
// 对话右侧的窄面板（SidePanel）同样能搜索、筛选、翻页，但仍一行一张。

// gridPageSize 是网格每页几张（页面 880 宽一行 6 张，3 行）。
const gridPageSize = 18

// gridKinds 是能按网格画的种类。
var gridKinds = map[string]bool{"idols": true, "supports": true, "memories": true}

// gridOption 是支援卡筛选的一项；icon 是素材包 sprites/ 下的图（游戏里同一个图标），空或取不到时只写字。
type gridOption struct{ key, label, icon string }

// supportGroups 是支援卡筛选的四组：同一组里选几项是「或」，组和组之间是「且」，一组一项都不选 = 不限。
var supportGroups = []struct {
	key, label string
	options    []gridOption
}{
	{"rarity", "稀有度", []gridOption{{"SSR", "SSR", ""}, {"SR", "SR", ""}, {"R", "R", ""}}},
	{"attr", "类型", []gridOption{
		{"vo", "声乐", "CommonAtlas/img_general_icon_support-type_vocal.png"},
		{"da", "舞蹈", "CommonAtlas/img_general_icon_support-type_dance.png"},
		{"vi", "视觉", "CommonAtlas/img_general_icon_support-type_visual.png"},
		{"assist", "辅助", "CommonAtlas/img_general_icon_support-type_assist.png"},
	}},
	{"plan", "流派", []gridOption{
		{"COMMON", "通用", "CommonAtlas/icon_plan_common.png"},
		{"PLAN1", "感性", "CommonAtlas/icon_plan_plan1.png"},
		{"PLAN2", "理性", "CommonAtlas/icon_plan_plan2.png"},
		{"PLAN3", "非凡", "CommonAtlas/icon_plan_plan3.png"},
	}},
	{"reward", "事件获得", []gridOption{{"card", "技能卡", ""}, {"item", "P 道具", ""}}},
}

// supportMeta 是 catalog supports 里一张支援卡的资料（流派、事件获得物、中日文名）。
type supportMeta struct {
	Name   map[string]string `json:"name"`
	Rarity string            `json:"rarity"`
	Type   string            `json:"type"`
	Plan   string            `json:"plan"`
	Events []struct {
		Card string `json:"card"`
		Item string `json:"item"`
	} `json:"events"`
}

// gridView 是一类卡的搜索词、筛选和页码（切走再回来还在）。
type gridView struct {
	query   string
	page    int
	filters bool                       // 支援卡筛选展开着
	support map[string]map[string]bool // 支援卡筛选：组 → 选中的项；没有这一组 = 不限
	avatars common.AvatarFilter        // 偶像卡按角色筛选
}

type gridState struct {
	views    map[string]*gridView
	supports map[string]supportMeta // 支援卡资料（catalog supports；没下载资料库时为空，流派、事件获得筛不出来）
	icons    map[string]string      // 筛选图标：gridOption.icon → 本机路径（取不到的不在）
	loaded   bool                   // 读过（「刷新」后重读）
}

func (g *gridState) view(kind string) *gridView {
	if g.views == nil {
		g.views = map[string]*gridView{}
	}
	if g.views[kind] == nil {
		g.views[kind] = &gridView{support: map[string]map[string]bool{}}
	}
	return g.views[kind]
}

// load 在后台读一次支援卡资料和筛选图标。
func (g *gridState) load(h plugin.Host) {
	if g.loaded {
		return
	}
	g.loaded = true
	home := h.Home()
	h.Go(func() func() {
		var d struct {
			Cards map[string]supportMeta `json:"cards"`
		}
		_ = h.Call(context.Background(), []string{"catalog", "supports"}).Decode(&d)
		icons := map[string]string{}
		if pack := common.PackDir(home); pack != "" {
			for _, grp := range supportGroups {
				for _, o := range grp.options {
					if o.icon == "" {
						continue
					}
					if p := filepath.Join(pack, "sprites", filepath.FromSlash(o.icon)); fileExists(p) {
						icons[o.icon] = p
					}
				}
			}
		}
		return func() { g.supports, g.icons = d.Cards, icons }
	})
}

func fileExists(p string) bool {
	st, err := os.Stat(p)
	return err == nil && !st.IsDir()
}

// cardID 是一行的卡编号（回忆是回忆技能卡的编号）。
func cardID(kind string, it map[string]any) string {
	if kind == "memories" {
		return str(it, "card_id")
	}
	return str(it, "id")
}

func idolItem(it map[string]any) common.IdolItem {
	return common.IdolItem{ID: str(it, "id"), Name: str(it, "name"), Rarity: str(it, "rarity"), Idol: str(it, "idol")}
}

// supportAttr 把扫描读到的属性（Vo / Da / Vi / Assist）或资料库的类型（vocal…、SupportCardType_Dance）统一成筛选的键。
func supportAttr(it map[string]any, meta supportMeta) string {
	v := strings.ToLower(or(str(it, "attr"), or(meta.Type, str(it, "type"))))
	switch strings.TrimPrefix(v, "supportcardtype_") {
	case "vo", "vocal":
		return "vo"
	case "da", "dance":
		return "da"
	case "vi", "visual":
		return "vi"
	case "assist":
		return "assist"
	}
	return ""
}

// supportMatches 是一张支援卡过不过筛选：同一组里任一项对上就行，每组都要对上。
func supportMatches(groups map[string]map[string]bool, it map[string]any, meta supportMeta) bool {
	values := map[string]string{
		"rarity": strings.ToUpper(strings.TrimSpace(or(str(it, "rarity"), meta.Rarity))),
		"attr":   supportAttr(it, meta),
		"plan":   strings.ToUpper(meta.Plan),
	}
	for group, chosen := range groups {
		if len(chosen) == 0 {
			continue
		}
		if group != "reward" {
			if !chosen[values[group]] {
				return false
			}
			continue
		}
		hit := false
		for _, e := range meta.Events {
			if (chosen["card"] && e.Card != "") || (chosen["item"] && e.Item != "") {
				hit = true
				break
			}
		}
		if !hit {
			return false
		}
	}
	return true
}

// gridMatch 是这张卡对不对得上搜索词：按空格分成几个词，每个都要在编号、卡名（中文 / 日文）或偶像名里出现，不分大小写。
func (g *gridState) gridMatch(kind string, it map[string]any, e *common.Entry, query string) bool {
	terms := strings.Fields(strings.ToLower(query))
	if len(terms) == 0 {
		return true
	}
	id := cardID(kind, it)
	fields := []string{id, str(it, "name"), str(it, "idol"), str(it, "title"), str(it, "card")}
	if e != nil {
		fields = append(fields, e.Name)
	}
	if kind == "supports" {
		m := g.supports[id]
		fields = append(fields, m.Name["zh"], m.Name["ja"])
	}
	hay := strings.ToLower(strings.Join(fields, " "))
	for _, t := range terms {
		if !strings.Contains(hay, t) {
			return false
		}
	}
	return true
}

// cards 是网格设置下的一类卡：搜索框、筛选、这一页的卡（页面是网格，窄面板一行一张）、翻页。
func (s *state) cards(c *ui.Context, h plugin.Host, kind string, items []map[string]any, side bool) {
	g := &s.grid
	g.load(h)
	v := g.view(kind)
	ids := make([]string, len(items))
	for i, it := range items {
		ids[i] = cardID(kind, it)
	}
	cat := common.Shared.Lookup(h, ids...)
	// TextInput 自己带状态，不能 .Key：key 给外面这一行
	ui.Row(c).Key("grid-search-" + kind).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
		before := v.query
		ui.TextInput(c, &v.query).Grow(1).FontSize(kit.FSmall).Placeholder("搜索" + kindName[kind] + "：卡名（中日文均可）、偶像名或编号")
		if v.query != "" && kit.Ghost(c.Key("grid-clear-"+kind), "清空").Clicked() {
			v.query = ""
		}
		if v.query != before {
			v.page = 0
		}
	})
	var idols []common.IdolItem
	switch kind {
	case "idols":
		idols = make([]common.IdolItem, len(items))
		for i, it := range items {
			idols[i] = idolItem(it)
		}
		if v.avatars.Draw(c, h, "grid-avatars", idols) {
			v.page = 0
		}
	case "supports":
		g.supportFilters(c, v)
	}
	rows := make([]map[string]any, 0, len(items))
	for i, it := range items {
		switch {
		case !g.gridMatch(kind, it, cat[ids[i]], v.query):
		case kind == "idols" && !v.avatars.Match(idols[i]):
		case kind == "supports" && !supportMatches(v.support, it, g.supports[ids[i]]):
		default:
			rows = append(rows, it)
		}
	}
	if len(rows) == 0 {
		kit.Note(c, "没有符合搜索和筛选条件的"+kindName[kind])
		return
	}
	if len(rows) < len(items) {
		kit.Note(c, fmt.Sprintf("符合条件 %d / %d 条", len(rows), len(items)))
	}
	from, to, pages := common.PageRange(len(rows), gridPageSize, &v.page)
	if side {
		s.listRows(c, h, kind, rows[from:to])
	} else {
		ui.Row(c).Key("grid-" + kind).Gap(kit.S3).Wrap().AlignItems(ui.Start).Children(func() {
			for i, it := range rows[from:to] {
				s.tile(c, h, kind, it, from+i)
			}
		})
	}
	common.Pager(c, "grid-pager-"+kind, &v.page, pages)
}

// supportFilters 是支援卡的「筛选」按钮和展开后的四组选项。
func (g *gridState) supportFilters(c *ui.Context, v *gridView) {
	ui.Row(c).Key("support-filter-bar").Gap(kit.S2).AlignItems(ui.Center).Children(func() {
		label := "筛选"
		if n := len(v.support); n > 0 {
			label = fmt.Sprintf("筛选（%d 项条件）", n)
		}
		if common.Chip(c, "support-filter-toggle", label, v.filters || len(v.support) > 0) {
			v.filters = !v.filters
		}
		if len(v.support) > 0 && kit.Ghost(c.Key("support-filter-reset"), "清除筛选").Clicked() {
			clear(v.support)
			v.page = 0
		}
	})
	if !v.filters {
		return
	}
	kit.Card(c).Key("support-filters").Children(func() {
		for _, grp := range supportGroups {
			chosen := v.support[grp.key]
			ui.Row(c).Key("support-group-" + grp.key).Gap(kit.S2).Wrap().AlignItems(ui.Center).Children(func() {
				ui.Text(c, grp.label).Width(64).Shrink(0).FontSize(kit.FNote).FontWeight(600).TextColor(kit.Ink2)
				if common.Chip(c, "support-"+grp.key+"-all", "不限", len(chosen) == 0) {
					delete(v.support, grp.key)
					chosen = nil
					v.page = 0
				}
				for _, o := range grp.options {
					if !g.optionChip(c, "support-"+grp.key+"-"+o.key, o, chosen[o.key]) {
						continue
					}
					if chosen == nil {
						chosen = map[string]bool{}
						v.support[grp.key] = chosen
					}
					if chosen[o.key] {
						delete(chosen, o.key)
						if len(chosen) == 0 { // 一项都不选 = 不限
							delete(v.support, grp.key)
							chosen = nil
						}
					} else {
						chosen[o.key] = true
					}
					v.page = 0
				}
			})
		}
	})
}

// optionChip 是带游戏图标的筛选项；图标取不到时只写字（common.Chip）。
func (g *gridState) optionChip(c *ui.Context, key string, o gridOption, on bool) bool {
	bm := kit.Bitmap(g.icons[o.icon])
	if bm == nil {
		return common.Chip(c, key, o.label, on)
	}
	b := ui.ButtonBase(c).Key(key).Label(o.label).Padding(kit.S0, kit.S3, kit.S0, kit.S1).Radius(99)
	if on {
		b = b.Background(kit.BrandT).Border(kit.Hair, kit.Warn)
	} else {
		b = b.Background(kit.CardBg).Border(kit.Hair, kit.Line)
	}
	return b.Children(func() {
		ui.Row(c).Gap(kit.S1).AlignItems(ui.Center).Children(func() {
			ui.Image(c, bm).Size(20, 20).Fit(ui.Contain).Shrink(0)
			t := ui.Text(c, o.label).FontSize(kit.FNote).SingleLine()
			if on {
				t.TextColor(kit.WarnInk)
			} else {
				t.TextColor(kit.Ink2)
			}
		})
	}).Clicked()
}

// tile 是网格里的一张卡：卡面、名字、一行要点（稀有度、等级突破 / 流派 / 获得时机），悬停看详细（同列表的悬停说明）。
func (s *state) tile(c *ui.Context, h plugin.Host, kind string, it map[string]any, i int) {
	var art, name, sub, rarity, meta, attr, tip string
	switch kind {
	case "idols":
		id := str(it, "id")
		if e := common.Shared.Get(h, id); e != nil {
			art = common.Shared.Sprite(h, e.Asset)
		}
		name, sub = or(str(it, "idol"), str(it, "name")), str(it, "title")
		if t, ch := common.SplitIdolName(common.Shared.Name(h, id, "")); ch != "" {
			name, sub = ch, t
		}
		if sub != "" {
			sub = "【" + sub + "】"
		}
		rarity, meta, tip = str(it, "rarity"), planName(str(it, "plan")), name+sub
	case "supports":
		id := str(it, "id")
		e := common.Shared.Get(h, id)
		art = common.Shared.Sprite(h, "support-"+id)
		ja := str(it, "name")
		name = or(ja, "未识别")
		if e != nil && e.Name != "" {
			name = e.Name
		}
		if lv := str(it, "level"); lv != "" {
			meta = "Lv" + lv
		}
		if b := str(it, "breaks"); b != "" {
			meta = strings.TrimSpace(meta + " · 突破 " + b)
		}
		rarity, attr = strings.TrimSpace(str(it, "rarity")), str(it, "attr")
		if id != "" {
			tip = common.Tip(e, common.Both(name, ja), strings.TrimSpace(rarity+" "+meta))
		}
	case "memories":
		id := str(it, "card_id")
		e := common.Shared.Get(h, id)
		ja := str(it, "card")
		name = or(ja, "未识别")
		if e != nil {
			name = or(e.Name, name)
			art = common.Shared.Sprite(h, e.Asset)
		}
		st, _ := it["stats"].(map[string]any)
		num := func(k string) string {
			if v, ok := st[k].(float64); ok {
				return fmt.Sprint(int64(v))
			}
			return "?"
		}
		sub = "Vo " + num("Vo") + " · Da " + num("Da") + " · Vi " + num("Vi")
		meta = or(labels.Timing(str(it, "timing")), "?")
		if id != "" {
			tip = common.Tip(e, common.Both(name, ja), "用在："+meta, sub)
		}
	}
	t := kit.Card(c).Key(fmt.Sprintf("grid-%s-%d", kind, i)).Width(132).Shrink(0).Gap(kit.S1).Padding(kit.S2)
	if tip != "" {
		t = t.Tooltip(tip)
	}
	t.Children(func() {
		kit.Thumb(c, art, 112, 112, kit.R8)
		ui.Row(c).Gap(kit.S1).AlignItems(ui.Center).Children(func() {
			if attr != "" {
				ui.Box(c).Size(7, 7).Radius(4).Background(kit.AttrColor(attr)).Shrink(0)
			}
			ui.Text(c, name).FontSize(kit.FNote).FontWeight(600).TextColor(kit.Ink).MaxLines(1).Ellipsis("…").Shrink(1)
		})
		if sub != "" {
			ui.Text(c, sub).FontSize(kit.FTag).TextColor(kit.Ink3).MaxLines(1).Ellipsis("…")
		}
		ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
			if rarity != "" {
				ui.Text(c, rarity).FontSize(kit.FMicro).FontWeight(700).TextColor(kit.InkOf(rarityColor(rarity)))
			}
			if meta != "" {
				ui.Text(c, meta).FontSize(kit.FTag).TextColor(kit.Ink2).MaxLines(1).Ellipsis("…").Shrink(1)
			}
		})
	})
}
