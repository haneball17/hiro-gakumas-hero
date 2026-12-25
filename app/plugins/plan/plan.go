// Package plan 是内置的「编成方案」插件：对话里的编成卡、编成方案页（出方案、看差在哪、写进游戏）、方案摘要上下文。
package plan

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/common"
)

// Summary 是 plan formation / plan show 的返回（只取界面用到的）。
type Summary struct {
	Created  string `json:"created"`
	Mode     string `json:"mode"` // 方案是给哪个模式出的：hajime / nia / hif（旧方案没有）
	MainAttr string `json:"main_attr"`
	Idol     struct {
		ID   string `json:"id"`
		Name string `json:"name"`
	} `json:"idol"`
	Support struct {
		Set   *int   `json:"set"`
		Error string `json:"error"`
		Own   []struct {
			ID         string   `json:"id"`
			Name       string   `json:"name"`
			Attr       string   `json:"attr"`
			Level      *int     `json:"level"`
			LevelNow   *int     `json:"level_now"`   // 推荐率选法：现在的等级（新方案同 Level；旧方案的 Level 是能升到的等级）
			LevelReach *int     `json:"level_reach"` // 推荐率选法：不用重复卡能升到的等级
			Why        []string `json:"why"`
			Share      *float64 `json:"share"`
			SPAttrs    []string `json:"sp_attrs"`
			SwappedIn  bool     `json:"swapped_in"`
		} `json:"own"`
		// 按排行榜推荐率排 + SP 卡数量（method = "rate"，11-27 用户）；"value" = 旧的按估值选
		Method      string         `json:"method"`
		ShareSource string         `json:"share_source"`
		SubAttr     string         `json:"sub_attr"`
		SPCards     map[string]int `json:"sp_cards"`
		SPNeed      map[string]int `json:"sp_need"`
		Shortages   []string       `json:"shortages"`
		Swaps       []struct {     // 为补 SP 换下 / 换上的卡
			Out   string `json:"out"`
			OutID string `json:"out_id"`
			In    string `json:"in"`
			InID  string `json:"in_id"`
			For   string `json:"for"`
		} `json:"swaps"`
		Missing []struct {
			ID        string   `json:"id"`
			Name      string   `json:"name"`
			Attr      string   `json:"attr"`
			Share     float64  `json:"share"`
			SPAttrs   []string `json:"sp_attrs"`
			Have      *int     `json:"have"`
			Reach     *int     `json:"reach"` // 不用重复卡能升到的等级
			Full      *int     `json:"full"`
			Instead   string   `json:"instead"`
			InsteadID string   `json:"instead_id"`
		} `json:"missing"`
		Rental *struct {
			ID        string `json:"id"`
			Name      string `json:"name"`
			Attr      string `json:"attr"`
			Estimated bool   `json:"estimated"`
		} `json:"rental"`
		// N278：要先升级的自有卡（现在等级 < 不用重复卡能升到的等级）和要多少支援卡强化 Pt；查不到消耗时 Pt 为 nil
		Upgrade []struct {
			ID          string `json:"support_card_id"`
			LevelTarget int    `json:"level_target"`
			Pt          *int   `json:"pt"`
		} `json:"upgrade"`
		UpgradePt *int `json:"upgrade_pt"` // 合计；有一张查不到就是 nil
	} `json:"support"`
	Memory struct {
		Set    *int   `json:"set"`
		Error  string `json:"error"`
		Chosen []struct {
			CardID  string   `json:"card_id"`
			Name    string   `json:"name"`
			Upgrade int      `json:"upgrade"`
			Timing  string   `json:"timing"`
			Share   *float64 `json:"share"`
			// 没强化打折后按多少算；Ranked = 使用率够格（不够的按流派表补位）
			ShareEff *float64 `json:"share_eff"`
			Ranked   bool     `json:"ranked"`
			Why      []string `json:"why"`  // 按使用率排时第一条是排行榜理由（使用率 / 没强化打折 / 中间入手）
			Slot     string   `json:"slot"` // 流派表的 A / B 栏和作用（排行外按流派表补位的卡才有）
			Role     string   `json:"role"`
		} `json:"chosen"`
		// 按排行榜使用率排（method = "rate"，12-01 用户：回忆也像支援卡一样排、说还差哪些）；"value" = 旧的按估值选
		Method      string    `json:"method"`
		ShareSource string    `json:"share_source"`
		Missing     []memMiss `json:"missing"`
		// 库存可疑 / 卡名读不出的记录数、库存扫描没读完：「库存没有」的卡可能其实有
		Unsure         int  `json:"unsure"`
		ScanIncomplete bool `json:"scan_incomplete"`
	} `json:"memory"`
	Notes []string `json:"notes"`
	// 写没写进游戏（这个方案自己的模式）：What 是写过的 support / memory；旧格式方案没有（nil）
	Written *struct {
		What []string `json:"what"`
		At   string   `json:"at"`
	} `json:"written"`
}

// memMiss 是一张缺的回忆（formation.missing_memories）：使用率前排、库存没有或你的那份不够好（没强化 / 中间试验后才入手）。
type memMiss struct {
	ID    string  `json:"card_id"`
	Name  string  `json:"name"`
	Share float64 `json:"share"`
	Have  *struct {
		Count int `json:"count"`
	} `json:"have"` // nil = 库存没有
	Why []string `json:"why"`
	// 拿到它时放哪：已在方案里（换成更好的一份）/ 放进空位 / 顶替 Instead / 只拿到它一张时顶替 AloneInstead / 都不是 = 排不进
	InPlan         bool   `json:"in_plan"`
	FillsEmpty     bool   `json:"fills_empty"`
	Instead        string `json:"instead"`
	InsteadID      string `json:"instead_id"`
	AloneFills     bool   `json:"alone_fills_empty"` // 空位被更高的缺卡占了，只拿到它一张时放进空位
	AloneInstead   string `json:"alone_instead"`
	AloneInsteadID string `json:"alone_instead_id"`
}

// memDest 是缺的回忆拿到后放哪（同 formation_plan._missing_dest），顶替的卡用中文名。
func memDest(m memMiss, zh func(id, ja string) string) string {
	switch {
	case m.InPlan:
		return "已在方案里，换成更好的一份"
	case m.FillsEmpty:
		return "拿到就放进空位"
	case m.Instead != "":
		return "现在顶替它的：" + zh(m.InsteadID, m.Instead)
	case m.AloneFills:
		return "只拿到它时放进空位（上面几张也拿到的话排不进）"
	case m.AloneInstead != "":
		return "只拿到它时顶替：" + zh(m.AloneInsteadID, m.AloneInstead) + "（上面几张也拿到的话排不进）"
	}
	return "比方案里的卡使用率都低，拿到也排不进"
}

// memDoubt 是「库存没有」可能不准的原因（库存没扫完 / 有可疑记录）；没有「库存没有」的卡时不说。
func memDoubt(p *Summary) string {
	none := false
	for _, m := range p.Memory.Missing {
		none = none || m.Have == nil
	}
	if !none {
		return ""
	}
	var why []string
	if p.Memory.ScanIncomplete {
		why = append(why, "回忆库存扫描没读完 / 有漏行（重扫回忆库存）")
	}
	if p.Memory.Unsure > 0 {
		why = append(why, fmt.Sprintf("有 %d 条扫描可疑 / 卡名读不出的记录（可疑的重扫可能读对；卡名读不出的要人在游戏里看一眼）", p.Memory.Unsure))
	}
	if len(why) == 0 {
		return ""
	}
	return "标「没有」的卡可能其实有：" + strings.Join(why, "；") + "。"
}

func decode(s string, v any) error { return json.Unmarshal([]byte(s), v) }

var scenarios = [][2]string{{"hif", "H.I.F"}, {"hajime", "初"}, {"nia", "N.I.A"}}

type state struct {
	plan     *Summary
	loading  bool
	reload   bool // 读取进行中又有人要重读（任务结束）：这次读完再读一次，最终显示最新状态
	err      string
	noPlan   bool   // 还没生成过方案（CLI 的 no_plan）：画空状态，不当出错（11-30 改后 critique P1）
	cardSeen string // 没方案时对话里出过的方案卡（Created）：每张只触发一次重读，读回来还是 no_plan 也不会每帧重读
	scenario int
	modeSet  bool // 编成页的模式已经按读到的方案定过（或用户自己选过）：不再跟着方案改
	attr     int  // 0 自动 1 Vo 2 Da 3 Vi
	spMain   int  // 主属性 SP 卡至少几张（缺省 2）
	spSub    int  // 副属性 SP 卡至少几张（缺省 1）
	busy     bool
	genOpen  bool   // 方案卡里「重新生成…」展开了
	genErr   string // 生成时的错误：写在生成按钮旁边，不放页顶
	// 写入游戏选的编成号（方案读到时取方案里的；和方案不一样时写入前先 plan set-slots 改方案）、下拉框显示的那一项；
	// setsFor 是取过号的那份方案（Created|Mode），同一份重读时不覆盖玩家选的号。slots 是读过的编成位现状（哪些空着）
	supSet, memSet   string
	supPick, memPick string
	setsFor          string
	writing          bool   // 正在改方案的编成号（改完才发起写入）
	writeErr         string // 改编成号失败的原因
	slots            []slotRow
	slotsLoaded      bool
	// 编成页（12-02 改版）：分页、展开了理由的行、「要你看一下」收起了、「怎么选的」展开了
	tab        int
	open       map[string]bool
	attnClosed bool
	howOpen    bool
	// 换偶像出方案（11-26 用户：编成方案页没法选偶像，原来只能在对话里说）；和开局页共用选择器
	pick common.IdolPicker
	// 编成登记（我的编成，按模式）和写进游戏时的编成名（11-28）
	reg        map[string]*regSlots
	regLoading map[string]bool
	regErr     map[string]string // 按模式：读失败的原因（编成变了 / 任务结束时清掉重读）
	regGen     int               // 登记清空一次加一：清空前发出的读取回来时丢掉，不把旧数据放回去
	name       string
}

type slotRow struct {
	Mode    string `json:"mode"`
	Kind    string `json:"kind"`
	Set     int    `json:"set"`
	Filled  *int   `json:"filled"`
	Carried bool   `json:"carried"` // N345：一键全收集这次没刷新、沿用旧读数的号
	ReadAt  string `json:"read_at"`
}

func newState() *state {
	return &state{scenario: 1, spMain: 2, spSub: 1, reg: map[string]*regSlots{}, regLoading: map[string]bool{}, regErr: map[string]string{},
		open: map[string]bool{}}
}

// New 建编成方案插件。
func New() *plugin.Plugin {
	s := newState()
	return &plugin.Plugin{
		ID:    "plan",
		Name:  "编成方案",
		Icon:  kit.IcLayers,
		Tools: []string{"plan formation", "plan show", "write-formation", "scan-formations"},
		Commands: []plugin.Command{
			{Name: "编成", Hint: "生成、对比并写入开局编成"},
		},
		Chips: []plugin.Chip{{Label: "/编成", Say: "/编成"}},
		Cards: map[string]plugin.CardView{
			"formation": func(c *ui.Context, h plugin.Host, card plugin.Card) {
				var p Summary
				b, _ := json.Marshal(card["plan"])
				if json.Unmarshal(b, &p) != nil {
					return
				}
				if s.plan != nil && p.Created > s.plan.Created {
					s.plan, s.err = nil, "" // 对话里出了比面板上更新的方案：面板下次重新读（旧卡不动缓存）
				}
				if s.noPlan && p.Created > s.cardSeen { // 面板显示「还没有方案」时对话里生成了一份：重读一次（#270 审查）
					s.cardSeen, s.noPlan = p.Created, false
				}
				kit.Card(c).MaxWidth(620).Children(func() {
					ui.Text(c, "开局编成方案").FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
					view(c, h, &p)
					if kit.Ghost(c.Key("open-plan"), "查看详情与写入 ›").Clicked() {
						h.OpenPanel("plan", "")
					}
				})
			},
		},
		Panel:        func(c *ui.Context, h plugin.Host, _ string) { s.panel(c, h) },
		OnJobEnd:     func(h plugin.Host, _ string, v *plugin.JobView) { s.onJobEnd(h, v) },
		ContextTitle: "编成方案",
		Context:      func(ctx context.Context, h plugin.Host) string { return summaryText(ctx, h) },
	}
}

// onJobEnd 是任务结束时的善后（原 OnJobEnd）。
func (s *state) onJobEnd(h plugin.Host, v *plugin.JobView) {
	if v == nil || v.Job == nil {
		return
	}
	if (s.plan != nil || s.noPlan) && v.Job.Kind != "scan-idols" { // 没方案时开局预检可能自动出了一份
		// 写编成会记「已写进游戏」，开局准备可能改挑空位：重读方案（号没变时下拉框里玩家选的号保留）
		s.load(h)
	}
	if v.Job.Kind == "scan-idols" || v.Job.Kind == "collect-all" {
		s.pick.Reload() // 一键全收集也扫偶像卡（12-03 群友：全收集后列表还是扫描前的）
	}
	if v.Job.Kind == "scan-idols" {
		return
	}
	// 其他任务（写编成、扫编成位、开局准备等）都可能动编成位：空位和编成登记下次画的时候重读
	s.slotsLoaded = false
	s.reg, s.regErr, s.regLoading = map[string]*regSlots{}, map[string]string{}, map[string]bool{}
	s.regGen++
}

// spTag 是 SP 卡的小标签：「Da SP」，全属性 SP 写「全属性 SP」；不是 SP 卡返回 ""。
func spTag(attrs []string) string {
	if len(attrs) == 0 {
		return ""
	}
	if len(attrs) >= 3 {
		return "全属性 SP"
	}
	var out []string
	for _, a := range attrs {
		out = append(out, labels.Attr(a))
	}
	return strings.Join(out, "/") + " SP"
}

func pill(c *ui.Context, text string, bg, fg ui.Color) {
	ui.Text(c, text).FontSize(kit.FTag).TextColor(kit.InkOf(fg)).Padding(kit.S0, kit.S2).Radius(99).Background(bg).Shrink(0)
}

func intStr(p *int) string {
	if p == nil {
		return "?"
	}
	return fmt.Sprint(*p)
}

// view 画对话里的编成方案卡：偶像和主属性、没定编成位的提醒、备注、支援卡（+租借）和回忆小块。编成页见 page.go。
func view(c *ui.Context, h plugin.Host, p *Summary) {
	pn := lookupNames(h, p)
	names, zh := pn.m, pn.zh
	head := zh(p.Idol.ID, p.Idol.Name)
	if p.MainAttr != "" {
		head += " · 主属性 " + labels.Attr(p.MainAttr)
	}
	if p.Support.Set != nil {
		head += " · 支援卡编成 " + intStr(p.Support.Set)
	}
	if p.Memory.Set != nil {
		head += " · 回忆编成 " + intStr(p.Memory.Set)
	}
	ui.Text(c, head).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
	// 11-26：编成号没定时开局会失败（「new 开局要编成号」），卡上要先说
	if p.Support.Set == nil || p.Memory.Set == nil {
		ui.Row(c).Gap(kit.S3).Padding(kit.S3, kit.S3).Radius(kit.R8).Background(kit.BadT).Children(func() {
			ui.Text(c, "未指定编成位").FontSize(kit.FNote).FontWeight(600).TextColor(kit.BadInk).Shrink(0)
			ui.Text(c, "未指定编成位时不能直接开局。在「编成方案」页选好支援卡、回忆各写进几号编成，再点写入游戏。").
				FontSize(kit.FNote).TextColor(kit.Ink).Wrap().Shrink(1)
		})
	}
	// 方案自己的备注（「建议手动挑」这类警告）：对话里的卡也显示，原来只在编成页里看得到
	if len(p.Notes) > 0 {
		for i, n := range p.Notes {
			if i == 3 {
				kit.Note(c, fmt.Sprintf("还有 %d 条备注，在编成页里。", len(p.Notes)-3))
				break
			}
			kit.Note(c, "· "+n)
		}
	}
	compactTiles(c, h, p, names, zh)
}

// compactTiles 是对话里编成方案卡的支援卡 / 回忆：和确认卡同一套小块（kit.Tiles），租借、回忆时机放行尾 tag，
// 回忆按 card_id 取图，鼠标停上去看效果（11-26 真窗口：原来「租借：名字」一行一张、回忆没图标）。
func compactTiles(c *ui.Context, h plugin.Host, p *Summary, names map[string]*common.Entry, zh func(id, ja string) string) {
	if p.Support.Error != "" {
		ui.Text(c, p.Support.Error).FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
	}
	var sup []kit.Tile
	for _, o := range p.Support.Own {
		name, lv := zh(o.ID, o.Name), "Lv"+intStr(o.Level)
		sup = append(sup, kit.Tile{Thumb: common.Shared.Sprite(h, "support-"+o.ID), Name: name, Note: lv,
			Tip: common.Tip(names[o.ID], common.Both(name, o.Name), lv, strings.Join(o.Why, "；"))})
	}
	if r := p.Support.Rental; r != nil {
		name := zh(r.ID, r.Name)
		if r.ID == "" && r.Name == "" {
			name = "开局时按实际列表挑"
		}
		t := kit.Tile{Tag: "租借", Name: name, Tip: common.Tip(names[r.ID], common.Both(name, r.Name), "租借：开局时从好友的支援卡里借这一张")}
		if r.ID != "" {
			t.Thumb = common.Shared.Sprite(h, "support-"+r.ID)
		}
		if r.Estimated {
			t.Note = "估算"
		}
		sup = append(sup, t)
	}
	if len(sup) > 0 {
		kit.Tiles(c, "plan-sup", "支援卡", sup)
	}
	if p.Memory.Error != "" {
		ui.Text(c, p.Memory.Error).FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
	}
	var mem []kit.Tile
	for _, m := range p.Memory.Chosen {
		plus := strings.Repeat("+", m.Upgrade)
		name := zh(m.CardID, m.Name) + plus
		t := kit.Tile{Tag: labels.Timing(m.Timing), Name: name,
			Tip: common.Tip(names[m.CardID], common.Both(name, m.Name+plus), "用在："+labels.Timing(m.Timing), strings.Join(m.Why, "；"))}
		if e := names[m.CardID]; e != nil && e.Asset != "" {
			t.Thumb = common.Shared.Sprite(h, e.Asset)
		}
		mem = append(mem, t)
	}
	if len(mem) > 0 {
		kit.Tiles(c, "plan-mem", "回忆", mem)
	}
}

func (s *state) load(h plugin.Host) {
	if s.loading {
		s.reload = true
		return
	}
	s.loading = true
	h.Go(func() func() {
		var p Summary
		r := h.Call(context.Background(), []string{"plan", "show"})
		err := r.Decode(&p)
		return func() {
			s.loading = false
			if s.reload { // 读的途中又要重读：这份可能是任务结束前的，应用完再读一次
				s.reload = false
				defer s.load(h)
			}
			if !r.OK && r.Error != nil && r.Error.Code == "no_plan" {
				s.err, s.plan, s.noPlan = "", nil, true
				return
			}
			if err != nil {
				s.err, s.noPlan = err.Error(), false
				if r.Error != nil && r.Error.Hint != "" { // 读不出来时 CLI 写了覆盖警告和备份路径，一起给人看（#270 CodeRabbit）
					s.err += "。" + r.Error.Hint
				}
				return
			}
			s.err, s.plan, s.noPlan = "", &p, false
			if !s.modeSet && p.Mode != "" {
				// 模式缺省跟着现在的方案走（自检：原来缺省是初，H.I.F 用户不改就点「重新生成」会出一份初的）
				for i, x := range scenarios {
					if x[0] == p.Mode {
						s.scenario = i
					}
				}
			}
			s.modeSet = true
		}
	})
}

func summaryText(ctx context.Context, h plugin.Host) string {
	var p Summary
	r := h.Call(ctx, []string{"plan", "show"})
	if err := r.Decode(&p); err != nil {
		if r.Error != nil && r.Error.Code != "no_plan" { // 读不出来不是「没方案」：别让 AI 引导重新生成把它覆盖掉（#270 复审）
			msg := "编成方案读不出来：" + r.Error.Message
			if r.Error.Hint != "" {
				msg += "（" + r.Error.Hint + "）"
			}
			return msg + "。"
		}
		return "还没有编成方案。"
	}
	if p.Idol.ID == "" && p.Idol.Name == "" {
		return "还没有编成方案。"
	}
	name := p.Idol.Name
	if e := common.Shared.Get(h, p.Idol.ID); e != nil && e.Name != "" {
		name = e.Name
	}
	parts := []string{"偶像 " + name}
	if p.MainAttr != "" {
		parts = append(parts, "主属性 "+labels.Attr(p.MainAttr))
	}
	if p.Support.Set != nil {
		parts = append(parts, "支援卡编成 "+intStr(p.Support.Set))
	}
	if p.Memory.Set != nil {
		parts = append(parts, "回忆编成 "+intStr(p.Memory.Set))
	}
	out := strings.Join(parts, "，")
	if len(p.Created) >= 10 {
		out += "（" + p.Created[5:10] + " 出的）"
	}
	return out
}
