package common

import (
	"context"
	"fmt"
	"sort"
	"strings"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// IdolItem 是一张扫描到的偶像卡（info idols 的一行）。
type IdolItem struct {
	ID     string `json:"id"`
	Name   string `json:"name"`
	Rarity string `json:"rarity"`
	// Idol 是扫描读到的偶像名（日文原文，不带【称号】）：偶像之路在列表页按这个名字找路线（CodeRabbit #122）
	Idol string `json:"idol"`
}

// BareIdol 是这张卡的偶像名（偶像之路用）：有扫描读到的就用它，没有从「【称号】偶像名」里去掉称号。
func (it IdolItem) BareIdol() string {
	if it.Idol != "" {
		return it.Idol
	}
	if i := strings.LastIndex(it.Name, "】"); i >= 0 {
		return strings.TrimSpace(it.Name[i+len("】"):])
	}
	return it.Name
}

// IdolPicker 是「选一张偶像卡」：读 info idols（扫描到的），筛选、点选。开局页和编成方案页共用。
type IdolPicker struct {
	Query   string
	Items   []IdolItem
	Chosen  IdolItem // Name 是点选时显示的名字（资料库的中文名）
	loaded  bool
	loadErr string // 读取偶像卡失败的原因（和「还没扫描过」分开，#121 review）
	// 设置「卡片显示：网格」时：按角色筛选和页码（列表时不用）
	avatars AvatarFilter
	page    int
}

// pickerPageSize 是网格每页几张。
const pickerPageSize = 12

// Reload 让下次画时重读列表（扫完偶像卡之后）。
func (p *IdolPicker) Reload() { p.loaded = false }

func (p *IdolPicker) load(h plugin.Host) {
	if p.loaded {
		return
	}
	p.loaded = true
	h.Go(func() func() {
		var d struct {
			Items []IdolItem `json:"items"`
		}
		r := h.Call(context.Background(), []string{"info", "idols"})
		why := ""
		if !r.OK {
			why = "读取失败"
			if r.Error != nil && r.Error.Message != "" {
				why = r.Error.Message
			}
		} else if err := r.Decode(&d); err != nil {
			why = "解析失败：" + err.Error()
		}
		return func() { p.Items, p.loadErr = d.Items, why }
	})
}

// ChosenName 是选中那张现在的显示名（换了语言也跟着变）。
func (p *IdolPicker) ChosenName(h plugin.Host) string {
	return Shared.Name(h, p.Chosen.ID, p.Chosen.Name)
}

// Draw 画选偶像卡：筛选框、已选、最多 12 行（按稀有度）；设置成网格时是按角色筛选 + 卡面网格，每页 12 张。
// key 区分同一窗口里的两个选择器。
func (p *IdolPicker) Draw(c *ui.Context, h plugin.Host, key string) {
	p.load(h)
	grid := Grid()
	kit.Section(c, "偶像卡")
	ui.Row(c).Key(key + "-query").Children(func() {
		before := p.Query
		ui.TextInput(c, &p.Query).Grow(1).Placeholder("输入偶像名或卡名筛选，例如 篠澤広 / 筱泽广").FontSize(kit.FSmall)
		if p.Query != before {
			p.page = 0
		}
	})
	if p.Chosen.ID != "" {
		ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
			ui.Icon(c, kit.IcCheck).FontSize(kit.IconS).TextColor(kit.GoodInk)
			ui.Text(c, "已选："+p.ChosenName(h)).FontSize(kit.FSmall).TextColor(kit.Ink)
		})
	}
	if p.loadErr != "" {
		kit.Note(c, "读取偶像卡失败："+p.loadErr)
		if kit.Secondary(c, "重试").Key(key + "-idol-picker-retry").Label("重新读取偶像卡").Clicked() {
			p.loadErr = ""
			p.Reload()
		}
		return
	}
	if len(p.Items) == 0 {
		kit.Note(c, "尚未扫描偶像卡，请前往「资料库 → 扫描」执行。")
		return
	}
	if grid && p.avatars.Draw(c, h, key+"-avatars", p.Items) {
		p.page = 0
	}
	// 名字取资料库的中文名（info idols 的 name 是扫描读到的日文原文）；筛选时中日文都认
	ids := make([]string, len(p.Items))
	for i, it := range p.Items {
		ids[i] = it.ID
	}
	cat := Shared.Lookup(h, ids...)
	name := func(it IdolItem) string {
		if e := cat[it.ID]; e != nil && e.Name != "" {
			return e.Name
		}
		return it.Name
	}
	q := strings.TrimSpace(p.Query)
	list := make([]IdolItem, 0, len(p.Items))
	for _, it := range p.Items {
		if grid && !p.avatars.Match(it) {
			continue
		}
		if q == "" || strings.Contains(it.Name, q) || strings.Contains(name(it), q) || strings.Contains(it.ID, q) {
			list = append(list, it)
		}
	}
	sort.SliceStable(list, func(i, j int) bool { return rarityRank(list[i].Rarity) < rarityRank(list[j].Rarity) })
	if grid {
		p.drawGrid(c, h, key, list, cat, name)
		return
	}
	ui.Column(c).Gap(kit.S0).Children(func() {
		for i, it := range list {
			if i >= 12 {
				kit.Note(c, fmt.Sprintf("还有 %d 张，输入名字筛选", len(list)-12))
				break
			}
			art := ""
			if e := cat[it.ID]; e != nil {
				art = Shared.Sprite(h, e.Asset)
			}
			label := name(it)
			if kit.RowButton(c, key+"-idol-"+it.ID, label, it.ID == p.Chosen.ID).Children(func() {
				kit.Thumb(c, art, 28, 28, 6)
				ui.Text(c, label).FontSize(kit.FSmall).TextColor(kit.Ink).MaxLines(1).Ellipsis("…")
				ui.Spacer(c)
				ui.Text(c, it.Rarity).FontSize(kit.FMicro).FontWeight(700).TextColor(kit.BrandInk)
			}).Clicked() {
				p.choose(it, label)
			}
		}
	})
}

// choose 选中一张：label 是显示名（资料库的中文名）。
func (p *IdolPicker) choose(it IdolItem, label string) {
	p.Chosen = it
	p.Chosen.Idol = it.BareIdol() // 换成中文显示名前先记下游戏里的偶像名（偶像之路按它在列表页找，CodeRabbit #122）
	p.Chosen.Name = label
}

// drawGrid 是网格版的偶像卡列表：卡面、偶像名、【卡名】、稀有度，每页 pickerPageSize 张。
func (p *IdolPicker) drawGrid(c *ui.Context, h plugin.Host, key string, list []IdolItem, cat map[string]*Entry, name func(IdolItem) string) {
	if len(list) == 0 {
		kit.Note(c, "没有符合搜索和角色筛选的偶像卡")
		return
	}
	from, to, pages := PageRange(len(list), pickerPageSize, &p.page)
	ui.Row(c).Key(key + "-idol-grid").Gap(kit.S3).Wrap().AlignItems(ui.Start).Children(func() {
		for i, it := range list[from:to] {
			art := ""
			if e := cat[it.ID]; e != nil {
				art = Shared.Sprite(h, e.Asset)
			}
			label := name(it)
			title, chara := SplitIdolName(label)
			if chara == "" {
				chara = label
			}
			b := ui.ButtonBase(c).Key(fmt.Sprintf("%s-grid-idol-%d", key, from+i)).Label(label).Width(132).Shrink(0).
				Padding(kit.S2).Radius(kit.R12).Background(kit.CardBg).Border(kit.Hair, kit.Line).Tooltip(label)
			switch {
			case it.ID != "" && it.ID == p.Chosen.ID:
				b = b.Background(kit.BrandT).Border(1.5, kit.Brand)
			case b.Hovered():
				b = b.Background(kit.Surface2).Border(1, kit.Warn)
			}
			if b.Children(func() {
				ui.Column(c).Gap(kit.S1).AlignItems(ui.Center).Children(func() {
					kit.Thumb(c, art, 96, 96, kit.R8)
					ui.Text(c, chara).FontSize(kit.FNote).FontWeight(600).TextColor(kit.Ink).MaxLines(1).Ellipsis("…")
					if title != "" {
						ui.Text(c, "【"+title+"】").FontSize(kit.FTag).TextColor(kit.Ink2).MaxLines(1).Ellipsis("…")
					}
					ui.Text(c, it.Rarity).FontSize(kit.FMicro).FontWeight(700).TextColor(kit.BrandInk)
				})
			}).Clicked() {
				p.choose(it, label)
			}
		}
	})
	Pager(c, key+"-idol-pager", &p.page, pages)
}

func rarityRank(r string) int {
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
