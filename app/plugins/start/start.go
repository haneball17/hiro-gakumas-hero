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
	{"tops", "TOPS", "等级考试（实验） · 新局从首页开始，达到 1 级后提前结束。", nil},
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
	topsRuns    int
	topsRetry   bool
	topsEntry   int
	topsRoutes  []string
	topsRoute   int
	topsLoading bool
	topsLoaded  time.Time
	moreOpen    bool // 开局页「更多设置」（刷回忆、考试出牌）展开了
	mode        int
	resume      bool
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
	dailyErr    string          // 日常选项没存上的原因（存上了清空）
	skip        map[string]bool // 日常清单里没勾的项（硬币扭蛋看 gachaMode，不在这里；home.go）
	// 首页弹窗（home.go）：领日常奖励的清单、开始培育的选择
	dailyOpen   bool
	produceOpen bool
	produceKey  string // 开始培育弹窗选中的那一项（按稳定的键记，列表刷新不换人；空 = 还没选）
	plan        *planBrief
	planAt      time.Time

	recent        []plugin.Job
	recentAt      time.Time
	recentLoading bool
	recentOK      bool // 读到过一次最近几局
	recentFresh   bool // 这次打开「开始培育」弹窗后读完了一次（成功或失败）：读完之前不能开始，免得按旧列表开（#248 复审）
	// recentGen：每次打开「开始培育」弹窗加一；读取带着发出时的代次，回来时代次旧了（打开弹窗前就发出的读）不算「这次打开后读完」，
	// 再补读一次（CodeRabbit #248）
	recentGen  int
	recentFail bool // 最近一次读失败
}

type planBrief struct {
	Idol struct {
		Name string `json:"name"`
	} `json:"idol"`
	Support struct {
		Set *int `json:"set"`
		// Levels 是推荐率选法按哪个等级排的：reach（能升到的等级，缺省）/ now（玩家选了不升级，按现在的等级重排，N278）
		Levels string `json:"levels"`
		Own    []struct {
			ID         string `json:"id"`
			Name       string `json:"name"`
			Level      *int   `json:"level"`
			LevelNow   *int   `json:"level_now"`   // 现在的等级（推荐率选法；同 level）
			LevelReach *int   `json:"level_reach"` // 不用重复卡能升到的等级（开局前要升级时 > level_now）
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

// upgradeTo 是这一局开局前要把哪几张支援卡升到几级（N278）：pending 的 prepare_upgrade「卡:目标等级,…」。
// 玩家选了「升级」但 pending 没带清单时 all 为真，按方案里的 level_reach。没选升级（开关关着、选了不升级、写入编成）时是零值：只写现在等级。
type upgradeTo struct {
	to  map[string]int
	all bool
}

func upgradeToOf(flags map[string]string) upgradeTo {
	var u upgradeTo
	for _, part := range strings.Split(flags["prepare-upgrade"], ",") {
		id, lv, ok := strings.Cut(strings.TrimSpace(part), ":")
		n, err := strconv.Atoi(lv)
		if !ok || id == "" || err != nil {
			continue
		}
		if u.to == nil {
			u.to = map[string]int{}
		}
		u.to[id] = n
	}
	u.all = u.to == nil && flags["support-upgrade"] == "yes"
	return u
}

// target 是这张卡开局前升到几级（不升返回 0）。
func (u upgradeTo) target(id string, reach *int) int {
	if n, ok := u.to[id]; ok {
		return n
	}
	if u.all && reach != nil {
		return *reach
	}
	return 0
}

// groups 是方案里的支援卡（自有 + 租借，共 6 格）和回忆，确认卡里逐项列出（11-25 review：只列两张、没有回忆）。
// up 是开局前要升级的卡（N278）：只有这些卡写「Lv1→60」，其余写现在等级。
func (pl *planBrief) groups(h plugin.Host, cat *common.Catalog, up upgradeTo) []plugin.ExplainGroup {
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
		now := o.LevelNow
		if now == nil {
			now = o.Level
		}
		if now != nil {
			lv = fmt.Sprintf("Lv%d", *now)
			// N278：只有这一局开局前真要升级的卡写「Lv1→60」；开关关着没问、选了不升级（levels=now）都只写现在等级，不暗示会升（review #2）
			if to := up.target(o.ID, o.LevelReach); to > *now && pl.Support.Levels != "now" {
				lv = fmt.Sprintf("Lv%d→%d", *now, to)
			}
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
			// 11-30 用户：「继续当前培育」统一叫「开始培育」，点了先弹窗选怎么开始；领日常奖励先弹清单勾选（home.go）
			{Label: "开始培育", Run: s.openProduce},
			{Label: "领日常奖励", Run: s.openDaily},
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
		// 「开始」「开始日常」钉在页面底部：偶像列表、日常清单再长也不用滚到底才能点（11-30 改后 critique P1）
		ActionBar: func(c *ui.Context, h plugin.Host, route string) {
			if route == "daily" {
				s.dailyBar(c, h)
				return
			}
			s.startBar(c, h)
		},
		OnJobEnd: func(_ plugin.Host, _ string, v *plugin.JobView) {
			if v != nil && v.Job != nil && (v.Job.Kind == "scan-idols" || v.Job.Kind == "collect-all") {
				// 扫完偶像卡、一键全收集（也扫偶像卡）：下次画面板重读列表（原来只读一次，要重开程序才看得到；
				// 12-03 群友：漏了一键全收集，全收集后开局页还是扫描前的空列表）
				s.pick.Reload()
			}
			s.recentAt = time.Time{} // 「最近几局」也重读
		},
		Explain: func(h plugin.Host, p hiroapi.Pending) (plugin.Explained, bool) {
			return s.explain(h, cat, p)
		},
		// N278：开局检查问「要不要升级支援卡」的问卡（shell.AskCard 做的，upgrade.go 画）
		Cards: map[string]plugin.CardView{
			"support_upgrade": func(c *ui.Context, h plugin.Host, card plugin.Card) { supportUpgradeCard(c, h, cat, card) },
		},
		Starters:     func(h plugin.Host) []plugin.Starter { return s.starters(h, cat) },
		Overlay:      func(c *ui.Context, h plugin.Host) { s.overlay(c, h) },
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
	case r.Kind == "tops":
		e.Title = "开始 TOPS 等级考试（实验）"
		e.Subtitle = "沿用游戏中选好的偶像和回忆编成"
		if r.Flags["command"] == "resume" {
			e.Title = "继续 TOPS 等级考试"
			e.Subtitle = "继续本账号上次中断的对局，当前局计入局数"
		}
		if r.Flags["tops-takeover"] == "true" {
			e.Title = "接管当前 TOPS 对局"
			e.Subtitle = "请确认游戏账号和路线。按可见手牌出牌，当前局计入局数"
		}
		if route := r.Flags["tops-route"]; route != "" {
			e.Rows = append(e.Rows, [2]string{"考试路线", route})
		}
		e.Rows = append(e.Rows, [2]string{"局数上限", or(r.Flags["max-runs"], "1") + " 局，达到 1 级提前结束"})
		e.Cost = "不再挑战，不使用钻石"
		if r.Flags["tops-retry"] == "true" {
			e.Cost = "允许免费重试和使用再挑战券，不使用钻石"
		}
		return e, true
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
		// 带了 --items 只做这几项：先写「这次做」，下面只写做的项的选项（#248 复审）
		does := func(string) bool { return true }
		if v, ok := r.Flags["items"]; ok {
			set := map[string]bool{}
			var names []string
			for _, id := range strings.Split(v, ",") {
				for _, t := range dailyTasks {
					if t.id == strings.TrimSpace(id) && !set[t.id] {
						set[t.id] = true
						names = append(names, t.name)
					}
				}
			}
			does = func(id string) bool { return set[id] }
			e.Rows = append(e.Rows, [2]string{"这次做", strings.Join(names, "、")})
		} else { // 没带 --items 是全做：也列出来，确认前就知道会领什么（11-30 critique P1-3）
			var names []string
			for _, t := range dailyTasks {
				if t.id != "shop" && t.id != "coin_gacha" { // 这两项下面单写买不买、抽不抽
					names = append(names, t.name)
				}
			}
			e.Rows = append(e.Rows, [2]string{"会领", strings.Join(names, "、")})
		}
		if does("contest") {
			if v := r.Flags["contest-pick"]; v != "" && v != "lowest" {
				e.Rows = append(e.Rows, [2]string{"竞赛对手", "第 " + v + " 位"})
			} else {
				e.Rows = append(e.Rows, [2]string{"竞赛对手", "综合力最低"})
			}
		}
		if does("shop") {
			// 商店 / 扭蛋做的时候总是写出来：没传就是不买 / 不抽（review：确认卡上看不出会不会花マニー）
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
		}
		if does("coin_gacha") {
			e.Rows = append(e.Rows, [2]string{"硬币扭蛋", gachaLabel(r.Flags["coin-gacha"])})
		}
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
			e.Groups = pl.groups(h, cat, upgradeTo{}) // 写入编成不升级支援卡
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
		case r.Kind == "hif" && r.Flags["mode"] == "main":
			// 本战不走编成步骤、也不选偶像：打的是游戏里选拔通过的那一局（群友 12-03：原来落到「沿用游戏当前编成」；#372 评审：写明以游戏为准）
			e.Rows = append(e.Rows, [2]string{"编成", "本战打游戏里选拔通过的那一局（偶像和回忆以游戏为准），不用编成"})
		case r.Flags["support-set"] != "" || r.Flags["memory-set"] != "":
			e.Rows = append(e.Rows, [2]string{"编成", fmt.Sprintf("游戏里的支援卡 %s 号、回忆 %s 号", or(r.Flags["support-set"], "当前"), or(r.Flags["memory-set"], "当前"))})
		default:
			pl := planOf(p)
			switch {
			case pl != nil && pl.Support.Set != nil:
				e.Rows = append(e.Rows, [2]string{"编成", fmt.Sprintf("沿用编成方案（支援卡 %d 号、回忆 %s 号）", *pl.Support.Set, intOr(pl.Memory.Set))})
				e.Groups = pl.groups(h, cat, upgradeToOf(r.Flags))
			case pl != nil && r.Flags["prepare"] == "true":
				// G1-F3（11-26）：方案还没定编成号，开局前在同一个任务里挑空着的编成位写进去；原来这里落到「沿用当前编成」，和上面那句说反了
				e.Rows = append(e.Rows, [2]string{"编成", "按编成方案（开局前自动选编成位写入）"})
				e.Groups = pl.groups(h, cat, upgradeToOf(r.Flags))
			default:
				e.Rows = append(e.Rows, [2]string{"编成", "沿用游戏当前编成"})
			}
		}
		shownNote := ""
		if note := r.Flags["prepare-note"]; note != "" && r.Flags["prepare"] == "true" {
			e.Rows = append(e.Rows, [2]string{"开局前", note})
			shownNote = note
		}
		// N278：玩家在问卡上点了「不升级」：写明方案按现在的等级重排了（CLI 已经写进「开局前」时不重复）
		if r.Flags["support-upgrade"] == "no" && !strings.Contains(shownNote, upgradeNoText) {
			e.Rows = append(e.Rows, [2]string{"支援卡", upgradeNoText})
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
	if row, ok := eventRow(r.Kind, r.Flags); ok {
		e.Rows = append(e.Rows, row)
	}
	if row, ok := thenMainRow(r.Kind, r.Flags); ok {
		e.Rows = append(e.Rows, row)
	}
	if row, ok := boostRowFor(r.Kind, r.Flags); ok {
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

func (s *state) loadTopsRoutes(h plugin.Host) {
	if s.topsLoading || (!s.topsLoaded.IsZero() && h.Now().Sub(s.topsLoaded) < time.Minute) {
		return
	}
	s.topsLoading = true
	h.Go(func() func() {
		var data struct {
			Routes []string `json:"routes"`
		}
		err := h.Call(context.Background(), []string{"run", "tops-routes"}).Decode(&data)
		return func() {
			s.topsLoading, s.topsLoaded = false, h.Now()
			if err != nil {
				return
			}
			selected := ""
			if s.topsRoute < len(s.topsRoutes) {
				selected = s.topsRoutes[s.topsRoute]
			}
			s.topsRoutes, s.topsRoute = data.Routes, 0
			for i, name := range data.Routes {
				if selected == name {
					s.topsRoute = i
				}
			}
		}
	})
}

func (s *state) panel(c *ui.Context, h plugin.Host) {
	if kit.Secondary(c, "选择育成设备").Key("start-device-picker").Clicked() {
		h.OpenPanel("settings", "game")
	}
	s.search.load(h) // 「更多设置」收起时也要按存着的考试出牌算摘要和命令（#270 审查：原来只在展开时读）
	m := modes[s.mode]
	kit.Section(c, "模式")
	ui.Row(c).Gap(kit.S2).Wrap().Children(func() {
		for i, x := range modes {
			b := ui.Button(c, x.name).Key("mode-"+x.id).FontSize(kit.FSmall).Padding(kit.S2, kit.S4).Radius(99)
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
	if m.id == "tops" {
		ui.Segmented(c, &s.topsEntry, "新开局", "继续上局", "接管当前局")
		if s.topsEntry == 1 {
			kit.Note(c, "请确认游戏仍在同一账号、同一局。当前局计入局数。")
		} else {
			s.loadTopsRoutes(h)
			if len(s.topsRoutes) > 1 {
				kit.Section(c, "考试路线")
				ui.Segmented(c, &s.topsRoute, s.topsRoutes...)
			} else if len(s.topsRoutes) == 1 {
				kit.Note(c, "考试路线 · "+s.topsRoutes[0])
			}
			if s.topsEntry == 2 {
				kit.Note(c, "请核对账号，停在奖励、选课、商店或突破页。助手按可见手牌出牌，跳过商店换卡和强化。")
			} else {
				kit.Note(c, "在游戏里选好偶像和回忆编成，再回到首页。助手只读取编成。")
			}
		}
		kit.Section(c, "最多挑战")
		ui.Segmented(c, &s.topsRuns, "1 局", "3 局", "5 局", "10 局")
		ui.Checkbox(c, &s.topsRetry, "允许免费重试和使用再挑战券")
		kit.Note(c, "重试不计入局数。助手不会使用钻石。")
		return
	}
	produce := m.id == "hif" || m.id == "hajime" || m.id == "nia"
	if produce {
		ui.Checkbox(c, &s.resume, "接着游戏里正在进行的培育")
		if s.resume {
			kit.Note(c, "下面选游戏里正在打的那张偶像卡（不按上一局猜）。")
		}
	}
	// 顺序：模式 → 偶像卡 → 阶段 / 难度 → 更多设置（11-30 critique：最关键的「选偶像卡」原来排在最后，一次摊开 7 个决定）
	if s.needIdol() {
		s.pick.Draw(c, h, "start")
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
	if eventKind(m.id) && !s.resume {
		s.search.drawEvent(c, h, m.id == "hif" && s.hifMain == 1)
		if m.id == "hif" && s.hifMain == 0 {
			s.search.drawThenMain(c, h)
		}
	}
	if produce && !s.resume {
		s.search.drawBoost(c, h, m.id == "hif" && s.hifMain == 1)
	}
	if m.id == "daily" {
		s.dailyChecklist(c, h)
	}
	// 不常改的收起来：刷回忆（只有初）、考试出牌；收起时标题后面写现在是什么
	groups := examGroups(m.id, s.hifMain, s.bothHifGroups())
	if m.id == "hajime" || len(groups) > 0 {
		if s.farm {
			s.moreOpen = true // 刷回忆开着时要填转写目标，展开
		}
		kit.Disclosure(c, "start-more", "更多设置", s.moreSummary(m.id, groups), &s.moreOpen, func() {
			ui.Column(c).Gap(kit.S3).Padding(kit.S2, 0, 0, 0).Children(func() {
				if m.id == "hajime" {
					kit.Section(c, "刷回忆（实验）")
					ui.Row(c).Key("farm-bad").Children(func() {
						ui.Checkbox(c, &s.farm, "BAD 育成刷回忆（目标评价 B）")
					}).Tooltip("仅拿取转写目标、初始卡与偶像固有卡，练习课卡线不通过，以 B 评价通关。租借回忆需在游戏内手动选择。")
					if s.farm {
						ui.Row(c).Key("farm-target").Children(func() {
							ui.TextInput(c, &s.farmTarget).Grow(1).Placeholder("转写目标（必填）：技能卡名或编号，逗号分隔，如 輝くキミへ").FontSize(kit.FSmall)
						})
						kit.Note(c, "需先在游戏内选好租借回忆并点击「開始する」，再勾选「接着游戏里正在进行的培育」并选择偶像卡。")
					}
				}
				s.search.draw(c, h, groups)
			})
		})
	}
}

// bothHifGroups：H.I.F 考试出牌要不要选拔、本战两组都列（接着打；或选拔新开一局勾了「打完接着打本战」）。
func (s *state) bothHifGroups() bool {
	if s.resume {
		return true
	}
	return modes[s.mode].id == "hif" && s.hifMain == 0 && s.search.useThenMain()
}

// needIdol：这一模式要不要选偶像卡（培育、偶像之路都要）。
// 接着打也要选（12-10 用户）：原来接着打藏起偶像卡、不发 --idol，后端沿用最近一局 trace 的偶像，
// 游戏里手动开的是别的偶像时整局按错的偶像打（12-09 千奈的局被当成广打）。
func (s *state) needIdol() bool {
	id := modes[s.mode].id
	return id == "hif" || id == "hajime" || id == "nia" || id == "tower"
}

// startBar 是开局页底部钉住的那一行：这一局是什么（或为什么开始不了）+「开始」。
func (s *state) startBar(c *ui.Context, h plugin.Host) {
	s.search.load(h) // 同上：收起「更多设置」直接点开始，也按存着的考试出牌发命令
	needIdol := s.needIdol()
	args, label := s.args()
	live := h.LiveJob() != ""
	ready := args != nil && !live
	reason := ""
	switch {
	case live:
		reason = "有任务在跑，跑完再开始"
	case args == nil:
		reason = label
		if reason == "" && needIdol && s.pick.Chosen.ID == "" {
			reason = "先选一张偶像卡"
		}
		if reason == "" {
			reason = "先选好上面的设置"
		}
	}
	// 原因 / 这一局是什么紧挨着按钮写（11-30 critique：原来在对面，没选偶像时还什么都不写）；点不了时灰按钮不靠半透明
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S3, 0, 0, 0).Children(func() {
		ui.Spacer(c)
		note := label
		if !ready {
			note = reason
		}
		if note != "" {
			ui.Text(c, note).FontSize(kit.FNote).TextColor(kit.Ink2).Shrink(1).MaxLines(2).Ellipsis("…")
		}
		if kit.PrimaryOff(c, "开始", !ready).Clicked() && ready {
			h.RunArgs(label, args)
		}
	})
}

// moreSummary 是「更多设置」收起时写在标题后面的那句：刷回忆开没开、考试怎么出牌。
func (s *state) moreSummary(mode string, groups []string) string {
	var parts []string
	if mode == "hajime" && s.farm {
		parts = append(parts, "刷回忆开着")
	}
	if a := s.search.args(groups); len(a) == 2 {
		flags := map[string]string{"exam-search": a[1], "mode": []string{"qualify", "main"}[s.hifMain]}
		if s.resume {
			flags["command"] = "resume" // 接着打 H.I.F：选拔、本战两组都写（#270 审查）
		}
		if s.bothHifGroups() && !s.resume {
			flags["then-main"] = "true" // 打完选拔接着打本战：同上两组都写
		}
		if row, ok := examSearchRow(mode, flags); ok {
			parts = append(parts, "考试出牌："+row[1])
		}
	}
	return strings.Join(parts, " · ")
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
	s.dailyChecklist(c, h)
}

// dailyBar 是日常页底部钉住的那一行：点不了时写原因 +「开始日常」。
func (s *state) dailyBar(c *ui.Context, h plugin.Host) {
	n, live := len(s.dailyChosen()), h.LiveJob() != ""
	off := n == 0 || live
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
		ui.Spacer(c)
		switch {
		case live:
			ui.Text(c, "有任务在跑，跑完再开始").FontSize(kit.FNote).TextColor(kit.Ink2)
		case n == 0:
			ui.Text(c, "至少勾选一项").FontSize(kit.FNote).TextColor(kit.Ink2)
		}
		if kit.PrimaryOff(c, "开始日常", off).Key("daily-go").Clicked() && !off {
			h.RunArgs("领日常奖励", s.dailyArgv(h))
		}
	})
}

var apItems = [4][2]string{{"pt", "支援强化点数获取提升"}, {"note", "笔记获取数提升"}, {"retry", "再挑战券"}, {"regen", "回忆再生成券"}}

var gachaPools = [4][2]string{{"friend", "友情"}, {"sense", "感性"}, {"logic", "理性"}, {"anomaly", "非凡"}}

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
	if s.needItems() { // 清单里有真的不做的项：只做勾上的几项（11-30，home.go needItems）
		var ids []string
		for _, t := range s.dailyChosen() {
			ids = append(ids, t.id)
		}
		if len(ids) > 0 { // 空的 --items 后端当成全做：一项没选时调用方不发起（#248 复审）
			a = append(a, "--items", strings.Join(ids, ","))
		}
	}
	// 没勾的项不传它的选项（#248 复审：只做活动费 + 礼物时确认卡上还写着竞赛第 2 位、商店推荐）
	if s.contestPick > 0 && s.taskDoes("contest") {
		a = append(a, "--contest-pick", fmt.Sprint(s.contestPick))
	}
	// 商店、扭蛋在命令行缺省是关的（花マニー / 币的事默认不做，review）：这里总是显式传，不做就是 off
	shop := s.taskDoes("shop")
	if shop {
		a = append(a, "--shop", []string{"off", "recommended", "all"}[s.shopMode])
	} else {
		a = append(a, "--shop", "off")
	}
	if shop && s.shopRefresh && s.shopMode != 0 {
		a = append(a, "--shop-refresh", "on")
	}
	if t := strings.TrimSpace(strings.ReplaceAll(s.shopItems, "，", ",")); t != "" && shop && s.shopMode != 0 {
		a = append(a, "--shop-items", t)
	}
	var ap []string
	for i, it := range apItems {
		if s.shopAP[i] && shop {
			ap = append(ap, it[0])
		}
	}
	if len(ap) > 0 {
		a = append(a, "--shop-ap", strings.Join(ap, ","))
	}
	gacha := s.gachaMode
	if !s.taskDoes("coin_gacha") {
		gacha = 0
	}
	switch gacha {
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
	case "tops":
		n := strconv.Itoa([...]int{1, 3, 5, 10}[s.topsRuns])
		a = append(a, "--max-runs", n)
		if s.topsEntry == 1 {
			a = append(a, "--command", "resume")
		} else if s.topsRoute < len(s.topsRoutes) {
			a = append(a, "--tops-route", s.topsRoutes[s.topsRoute])
		}
		if s.topsEntry == 2 {
			a = append(a, "--tops-takeover")
		}
		if s.topsRetry {
			a = append(a, "--tops-retry")
		}
		return a, "TOPS · 最多 " + n + " 局"
	case "daily":
		if len(s.dailyChosen()) == 0 { // 一项没选：不发起（#248 复审：原来发 --items ""，后端当成全做）
			return nil, "日常至少勾选一项"
		}
		return append(a, s.dailyArgs()...), "领日常奖励"
	case "tower":
		if s.pick.Chosen.ID == "" {
			return nil, "先选一张偶像卡"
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
	a = append(a, s.search.args(examGroups(m.id, s.hifMain, s.bothHifGroups()))...)
	farm := m.id == "hajime" && s.farm
	if farm && !s.resume {
		// 程序不会选租借回忆：新开一局会按游戏当前的回忆开，花了 AP 却几乎不是目标回忆（审查 #198 第 8 条）
		return nil, "刷回忆需先在游戏内选好租借回忆并点击「開始する」，再勾选「接着游戏里正在进行的培育」"
	}
	if farm {
		// 转写目标必填：不填时没有可靠的来源（租借回忆不在编成方案里），相谈删卡会连目标一起删
		t := strings.TrimSpace(strings.ReplaceAll(s.farmTarget, "，", ","))
		if t == "" {
			return nil, "刷回忆要填转写目标（在「更多设置」里）"
		}
		a = append(a, "--farm", "bad", "--farm-target", t)
	}
	if s.pick.Chosen.ID == "" {
		return nil, ""
	}
	a = append(a, "--idol", s.pick.Chosen.ID)
	if s.resume { // 接着打也带偶像卡（见 needIdol）：考试出牌、必拿卡、编成方案都按它
		if farm {
			return a, "继续 " + m.name + "（刷回忆 · " + s.pick.Chosen.Name + "）"
		}
		return a, "继续 " + m.name + "（" + s.pick.Chosen.Name + "）"
	}
	a = append(a, s.search.boostArgs()...)
	a = append(a, s.search.eventArgsFor(m.id)...)
	if m.id == "hif" && s.hifMain == 0 {
		a = append(a, s.search.thenMainArgs()...)
	}
	if len(m.diffs) > 0 {
		a = append(a, "--difficulty", m.diffs[min(s.diff, len(m.diffs)-1)])
	}
	return a, "开局 · " + m.name + "（" + s.pick.Chosen.Name + "）"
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
		if modes := modeName(j.Kind); j.Kind == "hif" || j.Kind == "hajime" || j.Kind == "nia" || j.Kind == "tower" || j.Kind == "tops" {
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
	gen := s.recentGen
	h.Go(func() func() {
		var st struct {
			Recent []plugin.Job `json:"recent"`
		}
		err := h.Call(context.Background(), []string{"run", "status"}).Decode(&st)
		return func() {
			s.recentLoading, s.recentAt, s.recentFail = false, h.Now(), err != nil
			if err == nil { // 读失败保留上次读到的（#248 复审：原来清成空，「接着打」就退回 H.I.F）
				s.recentOK = true
				sort.SliceStable(st.Recent, func(i, j int) bool { return st.Recent[i].StartedAt > st.Recent[j].StartedAt })
				s.recent = st.Recent
			}
			if gen != s.recentGen { // 弹窗打开前就发出的读：结果先收下，再补读一次，补读回来才放行「开始」
				s.recentAt = time.Time{}
				s.loadRecent(h)
				return
			}
			s.recentFresh = true
		}
	})
}

// starters 是首页（和对话欢迎页）的两张大卡：「开始培育」「领日常奖励」，点了都先弹窗（11-30，home.go）。
func (s *state) starters(h plugin.Host, cat *common.Catalog) []plugin.Starter {
	st := plugin.Starter{Label: "开始培育", Icon: kit.IcPlay, Action: "选择并开始", Run: s.openProduce,
		Sub: "再打一把上次的偶像、接着游戏里的培育，或选别的偶像"}
	if rs := s.replays(h, cat); len(rs) > 0 {
		st.Sub = "上次：" + rs[0].label + " · " + strings.TrimPrefix(rs[0].when, "上次 ")
		st.Art, st.Attr = rs[0].art, rs[0].attr
	}
	daily := plugin.Starter{Label: "领日常奖励", Sub: s.dailyBrief(h), Icon: kit.IcSparkles, Action: "勾选并开始", Run: s.openDaily}
	if h.LiveJob() != "" { // 有任务在跑：弹窗能打开、改选项，但开始不了（#248 复审）
		st.Action, daily.Action = "任务进行中，跑完再开始", "任务进行中，可先勾选"
	}
	return []plugin.Starter{st, daily}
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
	delete(params, "chained") // 选拔任务接着开的本战（服务内部参数）：再打一把是从首页开的本战，run start 也不认这个参数
	if idol, _ := params["idol"].(string); j.Kind == "tower" && strings.HasPrefix(idol, "i_card") {
		return nil // 旧的偶像之路记录存的是偶像卡编号：列表页按偶像名找，重放会停在列表页（CodeRabbit #197），首页不出这一项
	}
	argv := common.StartArgv(j.Kind, params)
	if len(argv) == 0 {
		return nil
	}
	return func(h plugin.Host) { h.RunArgs("用"+name+"再打一把"+mode, argv) }
}
