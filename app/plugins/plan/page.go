package plan

// 编成页（12-02 改版，用户看过原型后定：原来方案、缺的卡、生成、写入、编成位从上往下平铺，乱，找不到要看的）：
// 模式 → 方案卡（谁的方案、SP 够不够、写没写进游戏；「重新生成…」点开才出设置；底下是写入游戏：选号、编成名、对比差异）
// →「要你看一下」（只放要人判断 / 动手的事）→ 分页：方案（支援卡 / 回忆，点一行看理由）、缺的卡、游戏里的编成位。
// 这个模式还没有方案时：一张卡放生成表单，下面是编成位。

import (
	"context"
	"fmt"
	"strconv"
	"strings"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/common"
)

// 分页。
const (
	tabPlan = iota
	tabMissing
	tabSlots
)

// SetMax 是游戏里每种编成的号数（编成页左下「N/20」）。
const SetMax = 20

// pickHint 是方案还没定编成号时下拉框的第一项。
const pickHint = "选编成号"

func (s *state) panel(c *ui.Context, h plugin.Host) {
	if s.plan == nil && s.err == "" && !s.noPlan && !s.loading { // 每帧都走到这里：读取进行中别再要求重读
		s.load(h)
	}
	s.ensureSlots(h)
	names := make([]string, len(scenarios))
	for i, x := range scenarios {
		names[i] = x[1]
	}
	ui.Row(c).Gap(kit.S4).AlignItems(ui.Center).Wrap().Children(func() {
		before := s.scenario
		ui.Segmented(c, &s.scenario, names...)
		if s.scenario != before {
			s.modeSet = true
		}
		kit.Note(c, "初、N.I.A、H.I.F 的方案和编成位分开")
	})
	sc, modeName := scenarios[s.scenario][0], scenarios[s.scenario][1]
	if s.reg[sc] == nil && s.regErr[sc] == "" {
		s.loadReg(h, sc) // 写入的下拉框要写明每个号现在是谁的
	}
	if s.err != "" { // 读出错优先显示（#270 审查）
		kit.Callout(c, "plan-err", kit.CalloutBad, "没读到编成方案", s.err, false, kit.Act{Label: "再读一次", Do: func() {
			s.err = ""
			s.load(h)
		}})
	}
	if s.err == "" && s.planHere(sc) {
		p := s.plan
		s.syncSets()
		pn := lookupNames(h, p)
		s.planCard(c, h, p, pn, sc, modeName)
		s.attention(c, h, p, pn)
		ui.Tabs(c, &s.tab, "方案", missingTabLabel(p), "游戏里的编成位")
		switch s.tab {
		case tabMissing:
			s.missingTab(c, h, p, pn)
		case tabSlots:
			s.slotsTab(c, h, sc, modeName)
		default:
			s.planTab(c, h, p, pn)
		}
		return
	}
	s.emptyCard(c, h, sc, modeName)
	s.slotsTab(c, h, sc, modeName)
}

// planHere 是当前方案是不是这个模式的（旧方案没标模式，哪个模式都算）。
func (s *state) planHere(sc string) bool {
	return s.plan != nil && (s.plan.Mode == "" || s.plan.Mode == sc)
}

// syncSets 在读到一份新方案、或方案的编成号在别处被改了（开局改挑空位、agent 调 plan set-slots）时，
// 把写入用的编成号换成方案里的；同一份方案原样重读时不动，保留玩家在下拉框里选的。
func (s *state) syncSets() {
	key := s.plan.Created + "|" + s.plan.Mode + "|" + setStr(s.plan.Support.Set) + "|" + setStr(s.plan.Memory.Set)
	if key == s.setsFor {
		return
	}
	s.setsFor, s.supPick, s.memPick = key, "", ""
	s.supSet, s.memSet = setStr(s.plan.Support.Set), setStr(s.plan.Memory.Set)
}

func setStr(p *int) string {
	if p == nil {
		return ""
	}
	return strconv.Itoa(*p)
}

// missingTabLabel 是「缺的卡」分页的标题：带上「没有」的张数。
func missingTabLabel(p *Summary) string {
	n := 0
	for _, m := range p.Support.Missing {
		if m.Have == nil {
			n++
		}
	}
	for _, m := range p.Memory.Missing {
		if m.Have == nil {
			n++
		}
	}
	if n == 0 {
		return "缺的卡"
	}
	return fmt.Sprintf("缺的卡 · %d", n)
}

func divider(c *ui.Context) { ui.Box(c).Height(kit.Hair).Background(kit.Line) }

// planCard 是页顶的方案卡：偶像、模式、生成时间、SP 卡够不够、写没写进游戏；重新生成；写入游戏。
func (s *state) planCard(c *ui.Context, h plugin.Host, p *Summary, pn planNames, sc, modeName string) {
	kit.Card(c).Key("plan-card").Gap(kit.S4).Padding(kit.S5).Children(func() {
		ui.Row(c).Gap(kit.S4).AlignItems(ui.Start).Wrap().Children(func() {
			asset := ""
			if e := pn.m[p.Idol.ID]; e != nil {
				asset = e.Asset
			}
			kit.Thumb(c, common.Shared.Sprite(h, asset), 52, 52, kit.R12)
			ui.Column(c).Gap(kit.S1).Grow(1).Shrink(1).Basis(240).Children(func() {
				ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Children(func() {
					ui.Text(c, pn.zh(p.Idol.ID, p.Idol.Name)).FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink).Wrap()
					if p.MainAttr != "" {
						kit.AttrTag(c, p.MainAttr)
					}
				})
				line := modeName + " 方案"
				if p.Created != "" {
					line += " · " + short(p.Created) + " 生成"
				}
				if p.Support.Method == "rate" {
					line += " · 按排行榜推荐率选"
				}
				kit.Note(c, line)
				ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Wrap().Padding(kit.S1, 0, 0, 0).Children(func() {
					for _, a := range []string{p.MainAttr, p.Support.SubAttr} {
						if n, ok := p.Support.SPNeed[a]; ok && a != "" {
							have := p.Support.SPCards[a]
							bg, fg := kit.GoodT, kit.GoodInk
							if have < n {
								bg, fg = kit.WarnT, kit.WarnInk
							}
							pill(c, fmt.Sprintf("%s SP 卡 %d / %d", labels.Attr(a), have, n), bg, fg)
						}
					}
					if t, good := writtenTag(p); t != "" {
						bg, fg := kit.WarnT, kit.WarnInk
						if good {
							bg, fg = kit.GoodT, kit.GoodInk
						}
						pill(c, t, bg, fg)
					}
				})
			})
			ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
				label := map[bool]string{true: "收起", false: "重新生成…"}[s.genOpen]
				if kit.Secondary(c, label).Key("plan-regen").Clicked() {
					s.genOpen = !s.genOpen
				}
				if kit.Ghost(c.Key("plan-reload"), "刷新").Clicked() {
					s.err = ""
					s.load(h)
				}
			})
		})
		if s.genOpen {
			divider(c)
			s.genForm(c, h, sc, true)
		}
		divider(c)
		s.writeBlock(c, h, p, pn, sc, modeName)
	})
}

// writtenTag 是方案写没写进游戏的标签（good = 都写了）；旧格式的方案不记，返回 ""。
func writtenTag(p *Summary) (string, bool) {
	if p.Written == nil {
		return "", false
	}
	done := map[string]bool{}
	for _, w := range p.Written.What {
		done[w] = true
	}
	switch {
	case done["support"] && done["memory"]:
		t := "已写进游戏"
		if p.Written.At != "" {
			t += " · " + short(p.Written.At)
		}
		return t, true
	case done["support"]:
		return "支援卡已写进游戏，回忆还没有", false
	case done["memory"]:
		return "回忆已写进游戏，支援卡还没有", false
	}
	return "还没写进游戏", false
}

// genForm 是生成 / 重新生成的设置：偶像卡、主属性、SP 卡至少几张。has = 这个模式已有方案（按钮降成描边，主按钮留给写入）。
func (s *state) genForm(c *ui.Context, h plugin.Host, sc string, has bool) {
	ui.Column(c).Key("plan-gen").Gap(kit.S4).Children(func() {
		s.pick.Draw(c, h, "plan")
		idol := s.pick.Chosen.ID
		if idol == "" && has {
			idol = s.plan.Idol.ID
			if idol != "" {
				kit.Note(c, "未选择时沿用当前方案偶像。")
			}
		}
		ui.Row(c).Gap(kit.S4).AlignItems(ui.Center).Wrap().Children(func() {
			ui.Text(c, "主属性").FontSize(kit.FSmall).TextColor(kit.Ink2)
			ui.Segmented(c, &s.attr, "自动", "Vo", "Da", "Vi")
		})
		ui.Row(c).Gap(kit.S4).AlignItems(ui.Center).Wrap().Children(func() {
			ui.Text(c, "SP 卡至少：主属性").FontSize(kit.FSmall).TextColor(kit.Ink2)
			ui.Segmented(c, &s.spMain, "0", "1", "2", "3", "4")
			ui.Text(c, "副属性").FontSize(kit.FSmall).TextColor(kit.Ink2)
			ui.Segmented(c, &s.spSub, "0", "1", "2", "3")
		})
		kit.Note(c, "全属性 SP 的卡主、副属性各算一张。用最新扫描的支援卡和回忆库存；游戏里的编成不动，生成后再点「写入游戏」。")
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Children(func() {
			label := map[bool]string{true: "重新生成", false: "生成方案"}[has]
			off := s.busy || idol == ""
			var b ui.Element
			if has {
				b = kit.Secondary(c, label).Disabled(off)
			} else {
				b = kit.PrimaryOff(c, label, off)
			}
			if b.Clicked() && !off {
				s.generate(h, idol, sc, has)
			}
			switch {
			case s.busy:
				kit.Loading(c, "正在生成方案…")
			case idol == "":
				kit.Note(c, "先在上面选一张偶像卡")
			}
		})
		if s.genErr != "" {
			ui.Text(c, s.genErr).FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
		}
	})
}

// generate 出方案：这个模式已有方案时沿用写入那里选的编成号（没选就不带，写入时再选）。
func (s *state) generate(h plugin.Host, idol, sc string, has bool) {
	s.genErr = ""
	args := []string{"plan", "formation", "--idol", idol, "--mode", sc,
		"--sp-main", strconv.Itoa(s.spMain), "--sp-sub", strconv.Itoa(s.spSub)}
	if s.attr > 0 {
		args = append(args, "--main-attr", []string{"", "Vo", "Da", "Vi"}[s.attr])
	}
	if has {
		for _, x := range [][2]string{{"--support-set", s.supSet}, {"--memory-set", s.memSet}} {
			if x[1] != "" {
				args = append(args, x[0], x[1])
			}
		}
	}
	s.busy = true
	h.Go(func() func() {
		r := h.Call(context.Background(), args)
		return func() {
			s.busy = false
			if !r.OK && r.Error != nil {
				s.genErr = r.Error.Message
				if r.Error.Hint != "" {
					s.genErr += "（" + r.Error.Hint + "）"
				}
				return
			}
			s.genOpen, s.tab = false, tabPlan
			s.load(h)
		}
	})
}

// writeBlock 是方案卡底下的「写入游戏」：两个编成号下拉框（写明每个号现在是谁的）、编成名、写入（主按钮）、对比差异。
// 选的号和方案里的不一样时先 plan set-slots 改方案（不重新选卡），再发起写入。
func (s *state) writeBlock(c *ui.Context, h plugin.Host, p *Summary, pn planNames, sc, modeName string) {
	ui.Column(c).Key("plan-write").Gap(kit.S3).Children(func() {
		ui.Row(c).Gap(kit.S4).AlignItems(ui.Center).Wrap().Children(func() {
			ui.Text(c, "写入游戏").FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
			s.slotSelect(c, sc, "support", "支援卡编成", &s.supSet, &s.supPick)
			s.slotSelect(c, sc, "memory", "回忆编成", &s.memSet, &s.memPick)
			ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
				ui.Text(c, "编成名").FontSize(kit.FSmall).TextColor(kit.Ink2)
				ui.TextInput(c, &s.name).Placeholder("留空自动起名，如 Hiro HIF Da").FontSize(kit.FSmall).Width(220).Label("编成名")
			})
		})
		chosen := s.supSet != "" && s.memSet != ""
		nameOK := CheckName(s.name) == ""
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Children(func() {
			live := h.LiveJob() != ""                                // 任务在跑（写入 / 开局准备）：方案可能正被用着，不改它的编成号
			ok := chosen && nameOK && !s.writing && !live && !s.busy // 后台正在生成方案时不写：方案马上要换
			if kit.Primary(c, "写入游戏").Tooltip("将当前方案写入"+modeName+"的编成位").Disabled(!ok).Clicked() && ok {
				s.startWrite(h, sc, modeName, false)
			}
			// 对比差异按方案里存的号对比、不改方案：下拉框选了别的号时点不了（不然要先改方案，记成「还没写进游戏」）
			same := s.supSet == setStr(s.plan.Support.Set) && s.memSet == setStr(s.plan.Memory.Set)
			dry := chosen && same && !s.writing
			tip := "仅对比当前方案与游戏编成差异，不修改游戏"
			if chosen && !same {
				tip = "对比差异按方案里存的编成号对比；选了别的号要先写入，或者改回方案里的号"
			}
			if kit.Secondary(c, "对比差异").Tooltip(tip).Disabled(!dry).Clicked() && dry {
				s.startWrite(h, sc, modeName, true)
			}
			if s.writing {
				kit.Loading(c, "正在改方案的编成号…")
			}
			if live {
				ui.Text(c, "有任务在跑，等它结束再写入。").FontSize(kit.FNote).TextColor(kit.WarnInk)
			}
		})
		if why := CheckName(s.name); why != "" {
			ui.Text(c, why).FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
		}
		if !chosen {
			ui.Text(c, "先选支援卡、回忆各写进几号编成。").FontSize(kit.FNote).TextColor(kit.WarnInk).Wrap()
		} else {
			note := s.overwriteNote(sc, p)
			if s.supSet != setStr(p.Support.Set) || s.memSet != setStr(p.Memory.Set) {
				note += "选了和方案不同的号：「对比差异」按方案里存的号对比，要先写入或改回原号。"
			}
			kit.Note(c, note)
		}
		if s.writeErr != "" {
			ui.Text(c, s.writeErr).FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
		}
		kit.Note(c, fmt.Sprintf("编成名只能用英文字母、数字、空格、句点（.）、下划线（_）、连字符（-），最多 %d 字。写入后会在支持的平台尝试同时改游戏内的编成名，Mac 暂时跳过改名；填 off 不改名。", NameMax))
	})
}

// slotSelect 是一个编成号下拉框。*pick 是下拉框显示的那一项（选项文字随编成登记变，变了按 *set 重新对上），*set 是号。
func (s *state) slotSelect(c *ui.Context, sc, kind, label string, set, pick *string) {
	opts := s.slotOptions(sc, kind, *set)
	if !contains(opts, *pick) {
		*pick = optionFor(opts, *set)
	}
	ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
		ui.Text(c, label).FontSize(kit.FSmall).TextColor(kit.Ink2)
		c.Key("sel-" + kind)
		ui.Select(c, pick, opts).Label(label + "号")
	})
	*set = slotOf(*pick)
}

// slotOptions 是 1–20 号，每个写明现在是谁的 / 空着（编成登记、读编成位的结果）；方案没定号时第一项是「选编成号」。
func (s *state) slotOptions(sc, kind, cur string) []string {
	var out []string
	if n, err := strconv.Atoi(cur); err != nil || n < 1 || n > SetMax { // 没定号，或方案里的号不在 1–20：要玩家自己选，不默认 1 号
		out = append(out, pickHint)
	}
	for n := 1; n <= SetMax; n++ {
		out = append(out, s.slotLabel(sc, kind, n))
	}
	return out
}

func (s *state) slotLabel(sc, kind string, n int) string {
	base := fmt.Sprintf("%d 号", n)
	empty := base + " · 空"
	if d := s.staleDay(sc, kind, n); d != "" { // N345：沿用旧读数的号写上哪天读的，不说成现在空着
		empty += "（" + d + " 读）"
	}
	if r := s.regRow(sc, kind, n); r != nil {
		switch {
		case r.IdolName != "":
			return base + " · " + r.IdolName
		case r.State == "empty":
			return empty
		case slotTitle(r) != "":
			return base + " · " + slotTitle(r)
		}
	}
	if f := s.slotFilled(sc, kind, n); f != nil {
		if *f == 0 {
			return empty
		}
		return base + " · 有卡"
	}
	return base
}

func slotTitle(r *regSlot) string {
	switch {
	case r.GameName != nil && *r.GameName != "":
		return *r.GameName
	case r.Name != nil && *r.Name != "":
		return *r.Name
	}
	return ""
}

func (s *state) regRow(sc, kind string, n int) *regSlot {
	d := s.reg[sc]
	if d == nil {
		return nil
	}
	rows := d.Support
	if kind == "memory" {
		rows = d.Memory
	}
	for i := range rows {
		if rows[i].Set == n {
			return &rows[i]
		}
	}
	return nil
}

// staleDay：这个号在最近一次读数里是沿用上次的（carried）时给读到那天「12-10」，否则空串。
func (s *state) staleDay(sc, kind string, n int) string {
	for _, r := range s.slots {
		if r.Mode == sc && r.Kind == kind && r.Set == n && r.Carried && len(r.ReadAt) >= 10 {
			return r.ReadAt[5:10]
		}
	}
	return ""
}

func (s *state) slotFilled(sc, kind string, n int) *int {
	for _, r := range s.slots {
		if r.Mode == sc && r.Kind == kind && r.Set == n {
			return r.Filled
		}
	}
	return nil
}

func contains(xs []string, x string) bool {
	for _, y := range xs {
		if y == x {
			return true
		}
	}
	return false
}

// optionFor 是号 set 对应的那一项；没定号时是「选编成号」。
func optionFor(opts []string, set string) string {
	if set != "" {
		for _, o := range opts {
			if slotOf(o) == set {
				return o
			}
		}
	}
	return opts[0]
}

// slotOf 是下拉框那一项的号（「18 号 · …」→ "18"）；「选编成号」→ ""。
func slotOf(opt string) string {
	n, _, ok := strings.Cut(opt, " 号")
	if !ok {
		return ""
	}
	if _, err := strconv.Atoi(n); err != nil {
		return ""
	}
	return n
}

// overwriteNote 说清写进选的号会覆盖什么。
func (s *state) overwriteNote(sc string, p *Summary) string {
	var parts []string
	for _, k := range []struct{ kind, name, set string }{{"support", "支援卡", s.supSet}, {"memory", "回忆", s.memSet}} {
		n, err := strconv.Atoi(k.set)
		if err != nil {
			continue
		}
		head := fmt.Sprintf("%s %d 号", k.name, n)
		r := s.regRow(sc, k.kind, n)
		f := s.slotFilled(sc, k.kind, n)
		switch {
		case r != nil && r.State == "renamed": // 游戏里改过名的号先走改名提示：卡 ID / 偶像名对得上也一样，名字不是程序写的了
			own := "是程序写的、游戏里改过名的编成"
			if t := slotTitle(r); t != "" {
				own += "「" + t + "」"
			}
			parts = append(parts, head+own+"，写入会换掉")
		case r != nil && r.IdolCardID != "" && r.IdolCardID == p.Idol.ID:
			parts = append(parts, head+"是这张偶像卡之前写的，写入会更新")
		case r != nil && r.IdolName != "":
			parts = append(parts, head+"现在是 "+r.IdolName+" 的编成，写入会换掉")
		case r != nil && r.State == "user":
			own := "现在是你自己的编成"
			if t := slotTitle(r); t != "" {
				own += "「" + t + "」"
			}
			parts = append(parts, head+own+"，写入会换掉")
		case ((r != nil && r.State == "empty") || (f != nil && *f == 0)) && s.staleDay(sc, k.kind, n) != "":
			parts = append(parts, head+" "+s.staleDay(sc, k.kind, n)+" 读到是空的，现在可能有卡：原来有卡的话会被换掉")
		case (r != nil && r.State == "empty") || (f != nil && *f == 0):
			parts = append(parts, head+"空着")
		case f != nil:
			parts = append(parts, head+"里有卡，写入会换掉")
		default:
			parts = append(parts, head+"没读过：原来有卡的话会被换掉")
		}
	}
	return strings.Join(parts, "；") + "。写入会开一个任务，进度在「游戏运行现状」。"
}

// startWrite 发起写入 / 对比差异；选的号和方案不一样时先改方案的编成号。
func (s *state) startWrite(h plugin.Host, sc, modeName string, dry bool) {
	args := []string{"run", "start", "write-formation", "--scenario", sc}
	label := "写入 " + modeName + " 编成"
	if dry {
		args, label = append(args, "--dry-run"), "对比 "+modeName+" 编成差异"
	} else if n := strings.TrimSpace(s.name); n != "" {
		args = append(args, "--name="+n) // 一个参数：「-」开头的名字不会被 argparse 当成选项（#213 review）
	}
	run := func() { h.RunArgs(label, args) }
	s.writeErr = ""
	if dry || s.supSet == setStr(s.plan.Support.Set) && s.memSet == setStr(s.plan.Memory.Set) {
		run()
		return
	}
	s.writing, s.writeErr = true, ""
	cmd := []string{"plan", "set-slots", "--mode", sc, "--support-set", s.supSet, "--memory-set", s.memSet}
	h.Go(func() func() {
		var np Summary
		r := h.Call(context.Background(), cmd)
		err := r.Decode(&np)
		return func() {
			s.writing = false
			if err != nil {
				s.writeErr = "没改成方案的编成号：" + err.Error()
				if r.Error != nil && r.Error.Hint != "" { // 同生成失败：CLI 的 hint 一起给人看
					s.writeErr += "（" + r.Error.Hint + "）"
				}
				return
			}
			s.plan = &np
			run()
		}
	})
}

type attnItem struct {
	warn bool
	text string
	act  *kit.Act
}

// isHowNote 是讲选法的备注（「支援卡按…排」「回忆按…排」）：放进「怎么选的」，不算要人看的事。
func isHowNote(n string) bool {
	return strings.HasPrefix(n, "支援卡按") || strings.HasPrefix(n, "回忆按")
}

// attentionItems 是「要你看一下」：要升级的卡、SP 不够、库存可能不准（能点重扫）、方案的警告备注。
func attentionItems(h plugin.Host, p *Summary, pn planNames) []attnItem {
	var out []attnItem
	if p.Support.Method == "rate" {
		for _, o := range p.Support.Own {
			if now, reach := levels(o.Level, o.LevelNow, o.LevelReach); now != nil && reach != nil && *now < *reach {
				pt := ""
				if n := upgradePt(p, o.ID, *reach); n != nil {
					pt = "（约 " + thousands(*n) + " Pt）"
				}
				out = append(out, attnItem{warn: true, text: fmt.Sprintf("%s 现在 Lv%d，开局前先升到 Lv%d%s。", pn.zh(o.ID, o.Name), *now, *reach, pt)})
			}
		}
		if n := len(p.Support.Upgrade); n > 1 && p.Support.UpgradePt != nil {
			out = append(out, attnItem{warn: true, text: fmt.Sprintf("%d 张卡先升级合计约 %s Pt。", n, thousands(*p.Support.UpgradePt))})
		}
	}
	for _, x := range p.Support.Shortages {
		out = append(out, attnItem{warn: true, text: x})
	}
	if d := memDoubt(p); d != "" {
		out = append(out, attnItem{warn: true, text: d, act: &kit.Act{Label: "重新扫描回忆", Do: func() {
			h.RunArgs("扫描回忆", []string{"run", "start", "scan-memories"})
		}}})
	}
	for _, n := range p.Notes {
		if !isHowNote(n) {
			out = append(out, attnItem{text: n})
		}
	}
	return out
}

func (s *state) attention(c *ui.Context, h plugin.Host, p *Summary, pn planNames) {
	items := attentionItems(h, p, pn)
	if len(items) == 0 {
		return
	}
	ui.Column(c).Key("plan-attn").Gap(kit.S3).Padding(kit.S4, kit.S5).Radius(kit.R12).Background(kit.WarnT).Border(kit.Hair, kit.LineStr).Children(func() {
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
			ui.Text(c, "要你看一下").FontSize(kit.FSmall).FontWeight(650).TextColor(kit.Ink)
			pill(c, fmt.Sprintf("%d 条", len(items)), kit.BrandT, kit.WarnInk)
			ui.Spacer(c)
			if kit.Ghost(c.Key("attn-toggle"), map[bool]string{true: "展开", false: "收起"}[s.attnClosed]).Clicked() {
				s.attnClosed = !s.attnClosed
			}
		})
		if s.attnClosed {
			return
		}
		for i, it := range items {
			ui.Row(c).Key(fmt.Sprintf("attn-%d", i)).Gap(kit.S3).AlignItems(ui.Start).Children(func() {
				dot := kit.Ink3
				if it.warn {
					dot = kit.Brand
				}
				ui.Box(c).Size(7, 7).Radius(4).Background(dot).Shrink(0).Margin(kit.S2, 0, 0, 0)
				ui.Text(c, it.text).FontSize(kit.FSmall).TextColor(kit.Ink).Wrap().Grow(1).Shrink(1)
				if it.act != nil && kit.Ghost(c.Key(fmt.Sprintf("attn-act-%d", i)), it.act.Label).Clicked() {
					it.act.Do()
				}
			})
		}
	})
}

// cardRow 是方案里的一行卡：图、名字、等级 / 时机和标签、右边使用率；有理由时点一下展开。
type cardRow struct {
	key, thumb, name, attr, meta, right string
	radius                              float32
	share                               float64 // < 0 = 不画条
	tags                                []rowTag
	why                                 []string
	note                                string
}

type rowTag struct {
	text   string
	bg, fg ui.Color
}

func (s *state) drawRow(c *ui.Context, r cardRow) {
	open := s.open[r.key]
	more := len(r.why) > 0 || r.note != ""
	ui.Column(c).Key(r.key).Gap(kit.S1).Children(func() {
		b := kit.RowButton(c, r.key+"-btn", r.name, false).Padding(kit.S2, kit.S2)
		if b.Children(func() {
			kit.Thumb(c, r.thumb, 36, 36, r.radius)
			ui.Column(c).Gap(kit.S0).Grow(1).Shrink(1).Children(func() {
				ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
					if r.attr != "" {
						ui.Box(c).Size(7, 7).Radius(4).Background(kit.AttrColor(r.attr)).Shrink(0)
					}
					ui.Text(c, r.name).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).MaxLines(1).Ellipsis("…").Shrink(1)
				})
				ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Wrap().Children(func() {
					if r.meta != "" {
						ui.Text(c, r.meta).FontSize(kit.FTag).TextColor(kit.Ink2)
					}
					for _, t := range r.tags {
						pill(c, t.text, t.bg, t.fg)
					}
				})
			})
			ui.Column(c).Gap(kit.S1).AlignItems(ui.End).Shrink(0).Children(func() {
				if r.right != "" {
					ui.Text(c, r.right).FontSize(kit.FNote).FontWeight(600).TextColor(kit.Ink)
				}
				if r.share >= 0 {
					shareBar(c, r.share)
				}
			})
			if more {
				ic := kit.IcChevronRight
				if open {
					ic = kit.IcChevronDown
				}
				ui.Icon(c, ic).FontSize(kit.IconS).TextColor(kit.Ink2).Shrink(0)
			}
		}).Clicked() && more {
			s.open[r.key] = !open
		}
		if open && more {
			ui.Column(c).Gap(kit.S2).Padding(0, kit.S2, kit.S3, kit.S9+kit.S2).Children(func() {
				ui.Row(c).Gap(kit.S2).Wrap().Children(func() {
					for _, w := range r.why {
						pill(c, w, kit.Surface2, kit.Ink2)
					}
				})
				if r.note != "" {
					kit.Note(c, r.note)
				}
			})
		}
	})
}

// shareBar 是使用率 / 推荐率的小横条。
func shareBar(c *ui.Context, f float64) {
	const w float32 = 64
	f = max(0, min(1, f))
	ui.Box(c).Size(w, 4).Radius(2).Background(kit.Line).Children(func() {
		if f > 0 {
			ui.Box(c).Size(w*float32(f), 4).Radius(2).Background(kit.Brand)
		}
	})
}

// planTab 是「方案」分页：支援卡、回忆两栏（窄时上下），底下「怎么选的」。
func (s *state) planTab(c *ui.Context, h plugin.Host, p *Summary, pn planNames) {
	ui.Row(c).Gap(kit.S5).AlignItems(ui.Start).Wrap().Children(func() {
		kit.Card(c).Key("plan-sup").Grow(1).Shrink(1).Basis(340).Gap(kit.S1).Padding(kit.S4).Children(func() {
			s.supportList(c, h, p, pn)
		})
		kit.Card(c).Key("plan-mem").Grow(1).Shrink(1).Basis(340).Gap(kit.S1).Padding(kit.S4).Children(func() {
			s.memoryList(c, h, p, pn)
		})
	})
	var how []string
	for _, n := range p.Notes {
		if isHowNote(n) {
			how = append(how, n)
		}
	}
	if p.Support.Method == "rate" && p.Support.ShareSource != "" {
		how = append(how, "推荐率来自"+p.Support.ShareSource+"：先按每张卡不用重复卡能升到的等级折算（等级没到满级的打折），再按折算后的推荐率从高到低排、取前 5 张；SP 卡不够数时，把排名靠后的卡换成 SP 卡。")
	}
	if p.Memory.Method == "rate" && p.Memory.ShareSource != "" {
		how = append(how, "使用率来自"+p.Memory.ShareSource+"：按使用率排，没强化（前排多半强化过）/ 中间试验后才入手的往后放。")
	}
	if len(how) > 0 {
		kit.Disclosure(c, "plan-how", "怎么选的", "", &s.howOpen, func() {
			for _, n := range how {
				kit.Note(c, "· "+n)
			}
		})
	}
}

func listHead(c *ui.Context, title, note string) {
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Padding(0, kit.S2, kit.S2, kit.S2).Children(func() {
		ui.Text(c, title).FontSize(kit.FSmall).FontWeight(650).TextColor(kit.Ink)
		kit.Note(c, note)
	})
}

func (s *state) supportList(c *ui.Context, h plugin.Host, p *Summary, pn planNames) {
	listHead(c, "支援卡", "5 张 + 租借 · 点一行看理由")
	if p.Support.Error != "" {
		ui.Text(c, p.Support.Error).FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
	}
	rate := p.Support.Method == "rate"
	for i, o := range p.Support.Own {
		r := cardRow{key: fmt.Sprintf("sup-%d", i), thumb: common.Shared.Sprite(h, "support-"+o.ID), name: pn.zh(o.ID, o.Name),
			attr: o.Attr, radius: kit.R8, share: -1, why: o.Why}
		lv := "Lv" + intStr(o.Level)
		now, reach := levels(o.Level, o.LevelNow, o.LevelReach)
		if now != nil && reach != nil && *now < *reach {
			lv = "Lv" + intStr(now) + "，能升到 " + intStr(reach)
			if n := upgradePt(p, o.ID, *reach); n != nil {
				lv += "，约 " + thousands(*n) + " Pt"
			}
			if rate {
				r.tags = append(r.tags, rowTag{"先升级", kit.WarnT, kit.WarnInk})
			}
		}
		r.meta = strings.TrimPrefix(labels.Attr(o.Attr)+" · "+lv, " · ")
		if rate {
			r.right, r.share = "排行榜里没有", 0
			if o.Share != nil {
				r.right, r.share = fmt.Sprintf("推荐率 %.0f%%", *o.Share*100), *o.Share
			}
			if t := spTag(o.SPAttrs); t != "" {
				r.tags = append(r.tags, rowTag{t, kit.BrandT, kit.WarnInk})
			}
			if o.SwappedIn {
				r.tags = append(r.tags, rowTag{"为补 SP 换上", kit.BlueT, kit.BlueInk})
				for _, w := range p.Support.Swaps {
					if w.InID == o.ID && w.Out != "" {
						r.note = "为补够" + labels.Attr(w.For) + " SP 换下了 " + pn.zh(w.OutID, w.Out) + "。"
					}
				}
			}
		}
		s.drawRow(c, r)
	}
	if rt := p.Support.Rental; rt != nil {
		ui.Row(c).Key("sup-rental").Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S2, kit.S2).Children(func() {
			if rt.ID != "" {
				kit.Thumb(c, common.Shared.Sprite(h, "support-"+rt.ID), 36, 36, kit.R8)
			} else {
				ui.Box(c).Size(36, 36).Radius(kit.R8).Border(kit.Hair, kit.LineStr).Shrink(0)
			}
			name := pn.zh(rt.ID, rt.Name)
			if rt.ID == "" && rt.Name == "" {
				name = "开局时按实际列表挑"
			}
			ui.Column(c).Gap(kit.S0).Grow(1).Shrink(1).Children(func() {
				ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
					ui.Text(c, name).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).MaxLines(1).Ellipsis("…").Shrink(1)
					kit.AttrTag(c, rt.Attr) // 属性为空时 AttrTag 什么都不画
					pill(c, "租借", kit.Surface2, kit.Ink2)
					if rt.Estimated {
						pill(c, "估算", kit.Surface2, kit.Ink2)
					}
				})
				ui.Text(c, "开局时从好友的租借列表里挑").FontSize(kit.FTag).TextColor(kit.Ink2)
			})
		})
	}
}

// upgradePt 是这张卡升到 target 级要多少支援卡强化 Pt（plan show 的 support.upgrade）；没有这张卡、目标等级对不上或查不到消耗给 nil。
func upgradePt(p *Summary, id string, target int) *int {
	for _, u := range p.Support.Upgrade {
		if u.ID == id && u.LevelTarget == target {
			return u.Pt
		}
	}
	return nil
}

// thousands 把整数写成千分位：207700 → "207,700"。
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

// levels 是支援卡现在的等级和不用重复卡能升到的等级（没写的取 Level：新方案 Level 同现在的等级，旧方案 Level 是能升到的）。
func levels(level, now, reach *int) (*int, *int) {
	if now == nil {
		now = level
	}
	if reach == nil {
		reach = level
	}
	return now, reach
}

// memNote 是回忆行的使用率说明：排行外 / 太低按流派表补位 / 没强化打折后按多少算（方案按打折后的权重排，
// 只写原始使用率会看到「65% 排在 50% 后面」）。普通的返回 ""。
func memNote(share, eff *float64, ranked bool) string {
	switch {
	case share == nil:
		return ""
	case !ranked:
		return "太低，按流派表补位"
	case eff != nil && *eff < *share-0.005:
		return fmt.Sprintf("没强化，按 %.0f%% 算", *eff*100)
	}
	return ""
}

func (s *state) memoryList(c *ui.Context, h plugin.Host, p *Summary, pn planNames) {
	rate := p.Memory.Method == "rate"
	listHead(c, "回忆", map[bool]string{true: "4 份 · 按使用率", false: "4 份"}[rate])
	if p.Memory.Error != "" {
		ui.Text(c, p.Memory.Error).FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
	}
	for i, m := range p.Memory.Chosen {
		r := cardRow{key: fmt.Sprintf("mem-%d", i), name: pn.zh(m.CardID, m.Name) + strings.Repeat("+", m.Upgrade),
			radius: 18, share: -1, why: m.Why}
		if e := pn.m[m.CardID]; e != nil && e.Asset != "" {
			r.thumb = common.Shared.Sprite(h, e.Asset) // 回忆的图就是它那张技能卡
		}
		if t := labels.Timing(m.Timing); t != "" {
			r.tags = append(r.tags, rowTag{t, kit.Surface2, kit.Ink2})
		}
		if m.Slot != "" && m.Role != "" {
			r.meta = m.Slot + " 栏 · " + m.Role
		}
		if rate {
			switch {
			case m.Share == nil:
				r.right, r.share = "排行榜里没有", 0
			case !m.Ranked:
				r.right, r.share = fmt.Sprintf("使用率 %.1f%%", *m.Share*100), *m.Share
			default:
				r.right, r.share = fmt.Sprintf("使用率 %.0f%%", *m.Share*100), *m.Share
			}
			if n := memNote(m.Share, m.ShareEff, m.Ranked); n != "" {
				r.tags = append(r.tags, rowTag{n, kit.WarnT, kit.WarnInk})
			}
		}
		s.drawRow(c, r)
	}
	var lack []string
	for _, m := range p.Memory.Missing { // 只提拿到能排进方案的（「拿到也排不进」的不说「更常用」）
		if m.Have == nil && (m.InPlan || m.FillsEmpty || m.Instead != "" || m.AloneFills || m.AloneInstead != "") && len(lack) < 2 {
			lack = append(lack, fmt.Sprintf("%s（%.0f%%）", pn.zh(m.ID, m.Name), m.Share*100))
		}
	}
	if len(lack) > 0 {
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Padding(kit.S2, kit.S2, 0, kit.S2).Children(func() {
			ui.Text(c, "排行里更常用的 "+strings.Join(lack, "、")+" 库存里没扫到。").FontSize(kit.FNote).TextColor(kit.Ink2).Wrap().Grow(1).Shrink(1)
			if kit.Ghost(c.Key("mem-go-missing"), "看缺的卡").Clicked() {
				s.tab = tabMissing
			}
		})
	}
}

// missingTab 是「缺的卡」分页：支援卡、回忆两张卡，每张写明你的情况和拿到后放哪。
func (s *state) missingTab(c *ui.Context, h plugin.Host, p *Summary, pn planNames) {
	if len(p.Support.Missing) == 0 && len(p.Memory.Missing) == 0 {
		kit.EmptyState(c, "miss-none", "没有缺的卡", "排行榜前排的卡你都有，或者这份方案没有排行榜数据。")
		return
	}
	if len(p.Support.Missing) > 0 {
		kit.Card(c).Key("miss-sup").Gap(kit.S3).Padding(kit.S4).Children(func() {
			listHead(c, "支援卡", "推荐率高、你没有或要重复卡突破才升得上去的（光是等级低、升级就够的不算）")
			for i, m := range p.Support.Missing {
				ui.Row(c).Key(fmt.Sprintf("miss-%d", i)).Gap(kit.S3).AlignItems(ui.Center).Wrap().Padding(kit.S1, kit.S2).Children(func() {
					kit.Thumb(c, common.Shared.Sprite(h, "support-"+m.ID), 28, 28, 6)
					kit.AttrTag(c, m.Attr)
					ui.Text(c, pn.zh(m.ID, m.Name)).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).MaxLines(1).Ellipsis("…").Shrink(1)
					ui.Text(c, fmt.Sprintf("推荐率 %.0f%%", m.Share*100)).FontSize(kit.FTag).TextColor(kit.Ink2)
					if t := spTag(m.SPAttrs); t != "" {
						pill(c, t, kit.BrandT, kit.WarnInk)
					}
					if m.Have != nil {
						pill(c, "有，现在最高只能到 Lv"+intStr(m.Reach)+"/"+intStr(m.Full)+"（要重复卡突破）", kit.Surface2, kit.Ink2)
					} else {
						pill(c, "没有", kit.BadT, kit.Bad)
					}
					if m.Instead != "" {
						ui.Text(c, "现在顶替它的："+pn.zh(m.InsteadID, m.Instead)).FontSize(kit.FTag).TextColor(kit.Ink3) // 中文名优先（CodeRabbit #214）
					}
				})
			}
		})
	}
	if len(p.Memory.Missing) > 0 {
		kit.Card(c).Key("miss-mem").Gap(kit.S3).Padding(kit.S4).Children(func() {
			listHead(c, "缺的回忆", "使用率高、你没有或你的那份不够好（没强化 / 中间试验后才入手）的")
			if d := memDoubt(p); d != "" {
				ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Padding(kit.S2, kit.S3).Radius(kit.R8).Background(kit.WarnT).Children(func() {
					ui.Text(c, d).FontSize(kit.FNote).TextColor(kit.WarnInk).Wrap().Grow(1).Shrink(1)
					if kit.Secondary(c, "重新扫描回忆").Key("miss-rescan").Clicked() {
						h.RunArgs("扫描回忆", []string{"run", "start", "scan-memories"})
					}
				})
			}
			for i, m := range p.Memory.Missing {
				ui.Row(c).Key(fmt.Sprintf("memmiss-%d", i)).Gap(kit.S3).AlignItems(ui.Center).Wrap().Padding(kit.S1, kit.S2).Children(func() {
					asset := ""
					if e := pn.m[m.ID]; e != nil {
						asset = e.Asset
					}
					kit.Thumb(c, common.Shared.Sprite(h, asset), 28, 28, 14)
					ui.Text(c, pn.zh(m.ID, m.Name)).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).MaxLines(1).Ellipsis("…").Shrink(1)
					ui.Text(c, fmt.Sprintf("使用率 %.0f%%", m.Share*100)).FontSize(kit.FTag).TextColor(kit.Ink2)
					if m.Have == nil {
						pill(c, "没有", kit.BadT, kit.Bad)
					} else {
						for _, w := range m.Why {
							pill(c, w, kit.Surface2, kit.Ink2)
						}
					}
					ui.Text(c, memDest(m, pn.zh)).FontSize(kit.FTag).TextColor(kit.Ink3)
				})
			}
		})
	}
}

// slotsTab 是「游戏里的编成位」：读取按钮 + 编成登记。
func (s *state) slotsTab(c *ui.Context, h plugin.Host, sc, modeName string) {
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Children(func() {
		ui.Text(c, "游戏里的编成位（"+modeName+"）").FontSize(kit.FSmall).FontWeight(650).TextColor(kit.Ink).Grow(1)
		if kit.Secondary(c, "读取编成位").Tooltip("仅读取游戏内编成位，不修改数据").Clicked() {
			h.RunArgs("读取 "+modeName+" 编成位", []string{"run", "start", "scan-formations", "--scenario", sc})
		}
	})
	s.mySlots(c, h, sc, modeName)
}

// emptyCard 是这个模式还没有方案时的生成卡（读方案出错时也给，标题不说「没有方案」）。
func (s *state) emptyCard(c *ui.Context, h plugin.Host, sc, modeName string) {
	kit.Card(c).Key("plan-empty").Gap(kit.S4).Padding(kit.S6).Children(func() {
		title := modeName + " 还没有编成方案"
		if s.err != "" {
			title = "生成编成方案"
		}
		ui.Text(c, title).FontSize(kit.FHead).FontWeight(650).TextColor(kit.Ink)
		ui.Text(c, "选一张偶像卡生成：按 "+modeName+" 排行榜推荐率配好支援卡 5 张 + 租借、回忆 4 份，看过再写进游戏。").
			FontSize(kit.FSmall).TextColor(kit.Ink2).Wrap()
		if s.plan != nil && s.plan.Mode != "" && s.plan.Mode != sc {
			kit.Note(c, "当前方案是 "+common.Shared.Name(h, s.plan.Idol.ID, s.plan.Idol.Name)+" 的 "+modeLabel(s.plan.Mode)+" 方案，切到 "+modeLabel(s.plan.Mode)+" 能看到。")
		}
		s.genForm(c, h, sc, false)
		if kit.Ghost(c.Key("plan-reload-empty"), "刷新").Clicked() { // 在对话里生成过：点一下读回来
			s.noPlan = false
			s.load(h)
		}
	})
}

func modeLabel(mode string) string {
	for _, x := range scenarios {
		if x[0] == mode {
			return x[1]
		}
	}
	return mode
}

// ensureSlots 读一次编成位现状（哪些号空着），写入的下拉框用。
func (s *state) ensureSlots(h plugin.Host) {
	if s.slotsLoaded {
		return
	}
	s.slotsLoaded = true
	h.Go(func() func() {
		var d struct {
			Items []slotRow `json:"items"`
		}
		_ = h.Call(context.Background(), []string{"info", "formations"}).Decode(&d)
		return func() { s.slots = d.Items }
	})
}

// planNames 是一份方案里各张卡的资料库条目（中文名、图）。
type planNames struct {
	m  map[string]*common.Entry
	zh func(id, ja string) string
}

func lookupNames(h plugin.Host, p *Summary) planNames {
	var ids []string
	for _, o := range p.Support.Own {
		ids = append(ids, o.ID)
	}
	if p.Support.Rental != nil {
		ids = append(ids, p.Support.Rental.ID)
	}
	for _, w := range p.Support.Swaps {
		ids = append(ids, w.OutID)
	}
	for _, m := range p.Memory.Chosen {
		ids = append(ids, m.CardID)
	}
	for _, m := range p.Support.Missing {
		ids = append(ids, m.ID, m.InsteadID)
	}
	for _, m := range p.Memory.Missing {
		ids = append(ids, m.ID, m.InsteadID, m.AloneInsteadID)
	}
	ids = append(ids, p.Idol.ID)
	m := common.Shared.Lookup(h, ids...)
	return planNames{m: m, zh: func(id, ja string) string {
		if e := m[id]; e != nil && e.Name != "" {
			return e.Name
		}
		if ja != "" {
			return ja
		}
		return "?"
	}}
}
