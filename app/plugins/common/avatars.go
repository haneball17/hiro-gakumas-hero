package common

import (
	"fmt"
	"path/filepath"
	"strings"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// CharacterKey 是一张偶像卡归哪个角色：编号里的角色名（i_card-shro-3-018、i_card-skin-shro-3-007 → shro）；
// 没有编号（扫描没对上）时按偶像名在 names（偶像名 → 角色）里找，找不到就用偶像名本身（去掉空白）。
func CharacterKey(id, idol string, names map[string]string) string {
	if rest, ok := strings.CutPrefix(id, "i_card-"); ok {
		if k, _, ok := strings.Cut(strings.TrimPrefix(rest, "skin-"), "-"); ok && k != "" {
			return k
		}
	}
	n := strings.Join(strings.Fields(idol), "")
	if k := names[n]; k != "" {
		return k
	}
	return n
}

// AvatarFilter 是按角色多选的一排头像（资料库偶像卡网格、偶像卡选择器网格共用）：选中的角色在搜索、翻页时保留，一个都不选 = 全部。
// 角色从手上的偶像卡里来（不另读资料库）。头像先用素材包 ui/avatars/face_<角色>.png（透明头像，14 位），
// 没有的角色退回这个角色编号最小那张卡的资料库缩略图（catalog sprite，多半是 R 卡）。
type AvatarFilter struct {
	open   bool
	chosen map[string]bool
	names  map[string]string // 偶像名 → 角色：Draw 时按列表记下，给没有编号的卡归组
	faces  map[string]string // 角色 → 素材包头像路径（第一次画时查一次）
}

// face 是素材包里这个角色的透明头像；没有素材包或没有这个角色返回空串。
func (f *AvatarFilter) face(h plugin.Host, key string) string {
	if f.faces == nil {
		f.faces = map[string]string{}
		if pack := PackDir(h.Home()); pack != "" {
			if paths, err := filepath.Glob(filepath.Join(pack, "ui", "avatars", "face_*.png")); err == nil {
				for _, p := range paths {
					f.faces[strings.TrimSuffix(strings.TrimPrefix(filepath.Base(p), "face_"), ".png")] = p
				}
			}
		}
	}
	return f.faces[key]
}

type character struct{ key, name, card string }

// index 记下偶像名 → 角色，按在列表里第一次出现的顺序列出角色。
func (f *AvatarFilter) index(h plugin.Host, items []IdolItem) []character {
	f.names = map[string]string{}
	for _, it := range items {
		k := CharacterKey(it.ID, "", nil)
		if n := strings.Join(strings.Fields(it.BareIdol()), ""); k != "" && n != "" {
			f.names[n] = k
		}
	}
	var out []character
	ja := map[string]string{}
	at := map[string]int{}
	for _, it := range items {
		key := CharacterKey(it.ID, it.BareIdol(), f.names)
		i, seen := at[key]
		if !seen {
			i = len(out)
			at[key] = i
			out = append(out, character{key: key})
		}
		if it.ID != "" && (out[i].card == "" || it.ID < out[i].card) {
			out[i].card = it.ID
		}
		if ja[key] == "" {
			ja[key] = it.BareIdol()
		}
	}
	for i := range out {
		// 名字用资料库的中文名（「【卡名】偶像名」里的偶像名），查不到用扫描读到的日文
		_, name := SplitIdolName(Shared.Name(h, out[i].card, ""))
		out[i].name = or(name, or(ja[out[i].key], "未识别"))
	}
	return out
}

func or(s, d string) string {
	if s == "" {
		return d
	}
	return s
}

// Match 是这张卡在不在选中的角色里（一个都没选 = 都在）。要在同一帧的 Draw 之后调。
func (f *AvatarFilter) Match(it IdolItem) bool {
	return len(f.chosen) == 0 || f.chosen[CharacterKey(it.ID, it.BareIdol(), f.names)]
}

// Draw 画「按角色筛选」按钮和展开后的头像；选中的角色变了返回 true（调用方回到第 1 页）。
func (f *AvatarFilter) Draw(c *ui.Context, h plugin.Host, key string, items []IdolItem) bool {
	chars := f.index(h, items)
	changed := false
	ui.Row(c).Key(key + "-bar").Gap(kit.S2).AlignItems(ui.Center).Children(func() {
		label := "按角色筛选"
		if n := len(f.chosen); n > 0 {
			label = fmt.Sprintf("按角色筛选（已选 %d 位）", n)
		}
		if Chip(c, key+"-toggle", label, f.open || len(f.chosen) > 0) {
			f.open = !f.open
		}
		if len(f.chosen) > 0 && kit.Ghost(c.Key(key+"-clear"), "清除").Clicked() {
			clear(f.chosen)
			changed = true
		}
	})
	if !f.open {
		return changed
	}
	cards := make([]string, 0, len(chars))
	for _, ch := range chars {
		cards = append(cards, ch.card)
	}
	cat := Shared.Lookup(h, cards...)
	ui.Row(c).Key(key + "-avatars").Gap(kit.S2).Wrap().Children(func() {
		for _, ch := range chars {
			art := f.face(h, ch.key)
			if e := cat[ch.card]; art == "" && e != nil {
				art = Shared.Sprite(h, e.Asset)
			}
			on := f.chosen[ch.key]
			b := ui.ButtonBase(c).Key(key+"-chara-"+ch.key).Label(ch.name).Width(72).Shrink(0).Padding(kit.S1).
				Radius(kit.R8).Background(kit.CardBg).Border(kit.Hair, kit.Line)
			switch {
			case on:
				b = b.Background(kit.BrandT).Border(1.5, kit.Warn)
			case b.Hovered():
				b = b.Background(kit.Surface2)
			}
			if b.Children(func() {
				ui.Column(c).AlignItems(ui.Center).Gap(kit.S1).Children(func() {
					kit.Thumb(c, art, 48, 48, 24)
					ui.Text(c, ch.name).FontSize(kit.FTag).TextColor(kit.Ink).MaxLines(1).Ellipsis("…")
				})
			}).Clicked() {
				if f.chosen == nil {
					f.chosen = map[string]bool{}
				}
				if on {
					delete(f.chosen, ch.key)
				} else {
					f.chosen[ch.key] = true
				}
				changed = true
			}
		}
	})
	return changed
}

// Chip 是筛选里的一个胶囊按钮：选中时橙底橙框（同资料库的分页标签）。
func Chip(c *ui.Context, key, label string, on bool) bool {
	b := ui.Button(c, label).Key(key).FontSize(kit.FNote).Padding(kit.S1, kit.S3).Radius(99)
	if on {
		b = b.Background(kit.BrandT).TextColor(kit.WarnInk).Border(kit.Hair, kit.Warn)
	} else {
		b = b.Background(kit.CardBg).TextColor(kit.Ink2).Border(kit.Hair, kit.Line)
	}
	return b.Clicked()
}
