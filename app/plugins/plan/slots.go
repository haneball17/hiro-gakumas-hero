package plan

// 「我的编成」（用户 11-28）：这个模式支援卡 / 回忆每个登记过的号——游戏里叫什么、给谁、主属性、是程序写的还是你自己的。
// 按号码记（编成页左下「N/20」），不认卡。数据：hiro plan slots --mode <模式>（写编成、读编成位时记的 formation-registry.json）。

import (
	"context"
	"fmt"
	"regexp"
	"strings"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// regSlot 是编成登记里的一个号。
type regSlot struct {
	Set        int      `json:"set"`
	State      string   `json:"state"` // program / renamed / user / empty / unknown
	Name       *string  `json:"name"`
	GameName   *string  `json:"game_name"`
	IdolName   string   `json:"idol_name"`
	IdolCardID string   `json:"idol_card_id"`
	MainAttr   string   `json:"main_attr"`
	Cards      []string `json:"cards"`
	Filled     *int     `json:"filled"`
	WrittenAt  string   `json:"written_at"`
	SeenAt     string   `json:"seen_at"`
}

type regSlots struct {
	Support []regSlot `json:"support"`
	Memory  []regSlot `json:"memory"`
}

// NameMax 是游戏编成名的字数上限；nameRe 是程序能打进游戏的字（11-28 DMM 实测：中日文打不进去）。
const NameMax = 14

var nameRe = regexp.MustCompile(`^[A-Za-z0-9 ._-]+$`)

// CheckName 是编成名能不能写进游戏：不能就返回原因，能就 ""（空 = 自动起名，也算能）。
func CheckName(n string) string {
	n = strings.TrimSpace(n)
	switch {
	case n == "":
		return ""
	case len([]rune(n)) > NameMax:
		return fmt.Sprintf("编成名最多 %d 个字", NameMax)
	case !nameRe.MatchString(n):
		return "编成名只能用英文字母、数字、空格和 . _ -（中文、日文程序打不进游戏）"
	}
	return ""
}

var slotStates = map[string][3]any{ // 文字、前景、背景
	"program": {"程序写的", kit.Good, kit.GoodT},
	"renamed": {"游戏里改过名", kit.WarnInk, kit.WarnT},
	"user":    {"你自己的", kit.Blue, kit.BlueT},
	"empty":   {"空", kit.Ink3, kit.Surface2},
	"unknown": {"没读过", kit.Ink3, kit.Surface2},
}

func (s *state) loadReg(h plugin.Host, mode string) {
	if s.regLoading[mode] {
		return
	}
	s.regLoading[mode] = true
	gen := s.regGen
	h.Go(func() func() {
		var d regSlots
		err := h.Call(context.Background(), []string{"plan", "slots", "--mode", mode}).Decode(&d)
		return func() {
			if gen != s.regGen { // 读的途中登记清空过（写了编成）：这份是旧的，丢掉，下次画的时候重读
				return
			}
			s.regLoading[mode] = false
			if err != nil {
				s.regErr[mode] = err.Error()
				return
			}
			delete(s.regErr, mode)
			s.reg[mode] = &d
		}
	})
}

// mySlots 画「我的编成」。
func (s *state) mySlots(c *ui.Context, h plugin.Host, mode, modeName string) {
	kit.Section(c, "我的编成（"+modeName+"）")
	d := s.reg[mode]
	if d == nil {
		if e := s.regErr[mode]; e != "" {
			kit.Note(c, "读不到编成登记："+e)
			if kit.Ghost(c, "重试").Key("reg-retry-" + mode).Clicked() {
				delete(s.regErr, mode)
				s.loadReg(h, mode)
			}
		} else {
			s.loadReg(h, mode)
			kit.Note(c, "正在读编成登记…")
		}
		return
	}
	if len(d.Support) == 0 && len(d.Memory) == 0 {
		kit.Note(c, "还没有记录。程序写编成时会记下来；点「读编成位」会记下游戏里每个号现在的名字。")
		return
	}
	for _, k := range []struct {
		name string
		rows []regSlot
	}{{"支援卡", d.Support}, {"回忆", d.Memory}} {
		if len(k.rows) == 0 {
			continue
		}
		ui.Text(c, k.name).FontSize(kit.FNote).FontWeight(600).TextColor(kit.Ink2).Padding(kit.S1, 0, 0, 0)
		for _, r := range k.rows {
			slotRowView(c, k.name, r)
		}
	}
	kit.Note(c, "按编成号记（游戏编成页左下的「N/20」）。「游戏里改过名」= 程序写过、但读编成位时名字和写的时候不一样，可能被换过。")
}

func slotRowView(c *ui.Context, kind string, r regSlot) {
	st, ok := slotStates[r.State]
	if !ok {
		st = slotStates["unknown"]
	}
	title := ""
	switch {
	case r.GameName != nil && *r.GameName != "":
		title = *r.GameName
	case r.Name != nil && *r.Name != "":
		title = *r.Name
	default:
		title = "（没读到名字）"
	}
	var bits []string
	if r.IdolName != "" {
		bits = append(bits, r.IdolName)
	}
	if r.MainAttr != "" {
		bits = append(bits, labels.Attr(r.MainAttr)+"主属性")
	}
	if r.Filled != nil {
		bits = append(bits, fmt.Sprintf("%d 格有卡", *r.Filled))
	}
	if r.WrittenAt != "" {
		bits = append(bits, "写入 "+short(r.WrittenAt))
	}
	if r.SeenAt != "" {
		bits = append(bits, "读到 "+short(r.SeenAt))
	}
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S1, 0).Key(fmt.Sprintf("slot-%s-%d", kind, r.Set)).Children(func() {
		ui.Text(c, fmt.Sprintf("%d 号", r.Set)).FontSize(kit.FSmall).FontWeight(650).TextColor(kit.Ink).Width(44)
		ui.Column(c).Gap(kit.S0).Grow(1).Shrink(1).Children(func() {
			ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Wrap().Children(func() {
				ui.Text(c, title).FontSize(kit.FSmall).TextColor(kit.Ink).MaxLines(1).Ellipsis("…").Shrink(1)
				kit.Tag(c, st[0].(string), st[1].(ui.Color), st[2].(ui.Color))
			})
			if len(bits) > 0 {
				ui.Text(c, strings.Join(bits, " · ")).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
			}
		})
	})
}

// short 把「2026-11-28 14:02:33」写成「11-28 14:02」。
func short(t string) string {
	if len(t) >= 16 {
		return t[5:16]
	}
	return t
}
