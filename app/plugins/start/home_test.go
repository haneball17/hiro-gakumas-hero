package start

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// dailyDialogOf 打开首页「领日常奖励」弹窗（11-30：点了先出清单，不直接开）。
func dailyDialogOf(t *testing.T, home string) (*plugintest.Host, *ui.Tester, func() []string) {
	t.Helper()
	h := host()
	h.HomeDir = home
	p := New()
	st := p.Starters(h)
	if len(st) != 2 || st[1].Label != "领日常奖励" {
		t.Fatalf("首页第二张卡要是「领日常奖励」：%+v", st)
	}
	st[1].Run(h)
	if len(h.RunArgs_) != 0 {
		t.Fatalf("点卡不能直接开：%v", h.RunArgs_)
	}
	tt := ui.NewTester(func(c *ui.Context) { p.Overlay(c, h) }, 900, 1200)
	tt.Frame()
	last := func() []string {
		if len(h.RunArgs_) == 0 {
			return nil
		}
		return h.RunArgs_[len(h.RunArgs_)-1]
	}
	return h, tt, last
}

func TestDailyDialogListsAllTasks(t *testing.T) {
	_, tt, _ := dailyDialogOf(t, t.TempDir())
	for _, task := range dailyTasks {
		if !tt.HasText(task.name) {
			t.Errorf("清单里没有 %q：%q", task.name, tt.Texts())
		}
	}
	if !tt.HasText("已选 6 / 8 项") || !tt.HasText("将按顺序做 6 项；不花钱") { // 缺省：商店没东西买、扭蛋不抽，都不勾（设计稿）
		t.Errorf("缺省勾选：%q", tt.Texts())
	}
}

func TestDailyDialogUncheckNarrowsItems(t *testing.T) {
	home := t.TempDir()
	h, tt, last := dailyDialogOf(t, home)
	if err := tt.Click("礼物"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if err := plugintest.ClickButton(tt, "开始"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	got := strings.Join(last(), " ")
	if !strings.Contains(got, "run start daily --items activity_funds,assignment,contest,mission_reward,club_reward") {
		t.Fatalf("不勾礼物、扭蛋不抽：%q（%v）", got, h.RunArgs_)
	}
	// 记住了：下次打开还是不勾礼物
	b, err := os.ReadFile(filepath.Join(home, "daily-prefs.json"))
	if err != nil || !strings.Contains(string(b), `"skip": "presents,shop"`) {
		t.Fatalf("没记住：%v %s", err, b)
	}
	_, tt2, _ := dailyDialogOf(t, home)
	if !tt2.HasText("已选 5 / 8 项") {
		t.Errorf("重开后沿用：%q", tt2.Texts())
	}
}

func TestDailyDialogGachaCheckboxDrivesMode(t *testing.T) {
	_, tt, last := dailyDialogOf(t, t.TempDir())
	if err := tt.Click("硬币扭蛋"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !tt.HasText("自动 1 次") {
		t.Errorf("勾上扭蛋要出选项：%q", tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "开始"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	got := strings.Join(last(), " ")
	if strings.Contains(got, "--items") || !strings.Contains(got, "--coin-gacha auto") {
		t.Errorf("全勾：不传 --items、扭蛋自动 1 次：%q", got)
	}
}

func TestDailyDialogNothingCheckedCannotStart(t *testing.T) {
	h, tt, _ := dailyDialogOf(t, t.TempDir())
	if err := plugintest.ClickButton(tt, "全不选"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !tt.HasText("至少勾选一项") {
		t.Errorf("一项没勾要说：%q", tt.Texts())
	}
	_ = plugintest.ClickButton(tt, "开始")
	tt.Frame()
	if len(h.RunArgs_) != 0 {
		t.Errorf("一项没勾不能开始：%v", h.RunArgs_)
	}
}

// #248 复审：「全选」不碰要花钱的扭蛋和商店，按设好的来
func TestDailySelectAllLeavesSpendingAlone(t *testing.T) {
	_, tt, last := dailyDialogOf(t, t.TempDir())
	if err := plugintest.ClickButton(tt, "全不选"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if err := plugintest.ClickButton(tt, "全选"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !tt.HasText("已选 6 / 8 项") {
		t.Errorf("全选只勾不花钱的 6 项：%q", tt.Texts())
	}
	_ = plugintest.ClickButton(tt, "开始")
	tt.Frame()
	if got := strings.Join(last(), " "); !strings.Contains(got, "--coin-gacha off") || !strings.Contains(got, "--shop off") {
		t.Errorf("全选不能打开扭蛋、商店：%q", got)
	}
}

// #248 复审：勾上商店却没东西买时，缺省买推荐（只花金币），底部写会花什么
func TestDailyCheckShopDefaultsToRecommended(t *testing.T) {
	_, tt, _ := dailyDialogOf(t, t.TempDir())
	if err := tt.Click("商店"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !tt.HasText("将按顺序做 7 项；会花金币（推荐商品），不花钻石") {
		t.Errorf("勾上商店：%q", tt.Texts())
	}
}

// #248 复审：开局页选日常、一项没选时不能发起（原来发 --items ""，后端当成全做）
func TestDailyNothingChosenNoArgs(t *testing.T) {
	s := &state{}
	for i, m := range modes {
		if m.id == "daily" {
			s.mode = i
		}
	}
	for _, t := range dailyTasks {
		s.setTask(t.id, false)
	}
	if a, why := s.args(); a != nil || why == "" {
		t.Errorf("一项没选：%q %q", a, why)
	}
}

// #248 复审：有任务在跑时日常弹窗开不了始（勾选照样能改、记住）
func TestDailyDialogBlockedWhileLive(t *testing.T) {
	h, tt, _ := dailyDialogOf(t, t.TempDir())
	h.Live = "j9"
	tt.Frame()
	if !tt.HasText("有任务在跑，跑完再开始（勾选会先记住）") {
		t.Errorf("要说为什么开不了：%q", tt.Texts())
	}
	_ = plugintest.ClickButton(tt, "开始")
	tt.Frame()
	if len(h.RunArgs_) != 0 {
		t.Errorf("有任务在跑不能开始：%v", h.RunArgs_)
	}
}

// #248 复审：开始培育弹窗不预选（开局、续打都用掉培育次数）；有任务在跑时开不了始
func TestProduceDialogNoPreselectAndLive(t *testing.T) {
	h, p := host(), New()
	tt := produceDialog(t, h, p)
	if !tt.HasText("先选一种开始方式") {
		t.Errorf("不预选：%q", tt.Texts())
	}
	_ = plugintest.ClickButton(tt, "开始培育")
	tt.Frame()
	if len(h.RunArgs_) != 0 {
		t.Fatalf("没选不能开始：%v", h.RunArgs_)
	}
	h.Live = "j9"
	if err := plugintest.ClickButton(tt, "接着游戏里正在进行的培育"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !tt.HasText("有任务在跑，跑完再开始") || !tt.HasText("接着打") { // 选了接着打：主按钮写「接着打」
		t.Errorf("有任务在跑：%q", tt.Texts())
	}
	_ = plugintest.ClickButton(tt, "接着打")
	tt.Frame()
	if len(h.RunArgs_) != 0 {
		t.Errorf("有任务在跑不能开始：%v", h.RunArgs_)
	}
}

// #248 复审：读最近几局失败时保留上次读到的（原来清空，「接着打」就退回 H.I.F）
func TestLoadRecentFailureKeepsPrevious(t *testing.T) {
	h := host()
	s := &state{}
	s.loadRecent(h)
	if len(s.recent) == 0 {
		t.Fatal("先读到")
	}
	h.Resp["run status"] = hiroapi.Result{OK: false, Error: &hiroapi.CliError{Code: "service_down", Message: "服务没开"}}
	s.recentAt = time.Time{}
	s.loadRecent(h)
	if len(s.recent) == 0 || recentProduceKind(s.recent) != "nia" {
		t.Errorf("读失败要保留上次的：%v", s.recent)
	}
}

// #248 复审 ①：同一偶像两张卡、同一模式：两行「再打一把」分开（写全名），点第一行就用第一张卡开局。
func TestProduceDialogSameIdolTwoCards(t *testing.T) {
	h := plugintest.New(map[string]string{
		"catalog lookup": `{"items":{"i_card-skin-ttmr-3-0012":{"kind":"idols","name":"【Luna say maybe】月村手毬","rarity":"SSR","attr":"Vo"},` +
			`"i_card-skin-ttmr-3-0001":{"kind":"idols","name":"【学園生活】月村手毬","rarity":"SSR","attr":"Vo"}}}`,
		"catalog sprite": `{"path":""}`,
		"run status": `{"current":null,"recent":[
			{"id":"j8","kind":"hajime","state":"done","started_at":1763920000,"params":{"idol":"i_card-skin-ttmr-3-0012"}},
			{"id":"j7","kind":"hajime","state":"done","started_at":1763910000,"params":{"idol":"i_card-skin-ttmr-3-0001"}}]}`,
	})
	h.HomeDir = t.TempDir()
	tt := produceDialog(t, h, New()) // key 重复时测试器会 panic
	for _, s := range []string{"再打一把 初 · 【Luna say maybe】月村手毬", "再打一把 初 · 【学園生活】月村手毬"} {
		if !tt.HasText(s) {
			t.Errorf("没有 %q：%q", s, tt.Texts())
		}
	}
	if n := countTexts(tt, "用 1 次培育"); n != 2 { // 同一偶像两张卡：两行再打一把各标一个（#265 审查）
		t.Errorf("用 1 次培育要标 2 个：%d", n)
	}
	pickAndStart(t, tt, "再打一把 初 · 【Luna say maybe】月村手毬", "再打一把")
	if len(h.RunArgs_) != 1 || !strings.Contains(strings.Join(h.RunArgs_[0], " "), "--idol i_card-skin-ttmr-3-0012") {
		t.Errorf("要用第一张卡开：%v", h.RunArgs_)
	}
}

// #248 复审 ④：每次打开都重读最近几局；读完之前不能开始（免得按旧列表开局）。
func TestProduceDialogRereadsOnOpen(t *testing.T) {
	h, p := host(), New()
	produceDialog(t, h, p)
	count := func() int {
		n := 0
		for _, c := range h.Calls {
			if strings.Join(c, " ") == "run status" {
				n++
			}
		}
		return n
	}
	before := count()
	for _, ch := range p.Chips {
		if ch.Label == "开始培育" {
			ch.Run(h)
		}
	}
	if count() != before+1 {
		t.Errorf("打开弹窗要重读：%d → %d", before, count())
	}
	// 已经读到过（最近一局 N.I.A），重开时游戏里换成了初：重读还没回来时不能按旧列表开
	h2 := host()
	var pending []func()
	s2 := &state{}
	g := &goHold{Host: h2, hold: &pending}
	flush := func() {
		for len(pending) > 0 {
			f := pending[0]
			pending = pending[1:]
			f()
		}
	}
	s2.openProduce(g)
	flush()
	s2.produceOpen = false
	h2.Resp["run status"] = hiroapi.Result{OK: true, Data: []byte(`{"current":null,"recent":[{"id":"j9","kind":"hajime","state":"running","started_at":1763990000}]}`)}
	s2.openProduce(g)
	tt := ui.NewTester(func(c *ui.Context) { s2.produceDialog(c, g) }, 900, 900)
	tt.Frame()
	if err := plugintest.ClickButton(tt, "接着游戏里正在进行的培育"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !tt.HasText("正在读最近几局…") {
		t.Errorf("重读完之前要等：%q", tt.Texts())
	}
	_ = plugintest.ClickButton(tt, "去选偶像卡")
	if h2.Panel[0] != "" || s2.resume {
		t.Fatalf("重读完之前不能按旧列表去开局页：%v", h2.Panel)
	}
	flush()
	tt.Frame()
	_ = plugintest.ClickButton(tt, "去选偶像卡")
	tt.Frame()
	if h2.Panel[0] != "start" || modes[s2.mode].id != "hajime" || !s2.resume || len(h2.RunArgs_) != 0 {
		t.Errorf("读完后按最新一局（初）去开局页接着打：%v %s %v", h2.Panel, modes[s2.mode].id, h2.RunArgs_)
	}
}

// CodeRabbit #248：打开弹窗时正好有一次早先发出的读在路上（首页卡触发的），它回来不能算「这次打开后读完」；要补读一次。
func TestProduceDialogIgnoresReadStartedBeforeOpen(t *testing.T) {
	h := host()
	var pending []func()
	s := &state{}
	g := &goHold{Host: h, hold: &pending}
	flush1 := func() {
		f := pending[0]
		pending = pending[1:]
		f()
	}
	s.loadRecent(g) // 早先发出的读：读到的还是旧的（最近一局 N.I.A）
	h.Resp["run status"] = hiroapi.Result{OK: true, Data: []byte(`{"current":null,"recent":[{"id":"j9","kind":"hajime","state":"running","started_at":1763990000}]}`)}
	s.openProduce(g) // 打开时那次读还在路上
	flush1()         // 旧的读回来
	if s.recentFresh {
		t.Fatal("打开前发出的读回来，不能放行「开始」")
	}
	if len(pending) != 1 {
		t.Fatalf("旧读回来后要补读一次：%d", len(pending))
	}
	flush1() // 补读回来（读的是打开后的状态：初）
	if !s.recentFresh || len(s.recent) == 0 || s.recent[0].Kind != "hajime" {
		t.Fatalf("补读回来才放行，且按最新一局：fresh=%v recent=%v", s.recentFresh, s.recent)
	}
}

// goHold 把 Go 的回调攒着，测「还在读」的状态。
type goHold struct {
	*plugintest.Host
	hold *[]func()
}

func (g *goHold) Go(work func() func()) {
	if apply := work(); apply != nil {
		*g.hold = append(*g.hold, apply)
	}
}

// #248 复审 ⑤：选中的「再打一把」刷新后没了：清掉选择，让人重选。
func TestProduceDialogPickGoneAfterRefresh(t *testing.T) {
	h, p := host(), New()
	tt := produceDialog(t, h, p)
	if err := plugintest.ClickButton(tt, "再打一把 初 · 月村手毬"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if tt.HasText("先选一种开始方式") {
		t.Fatal("选上了")
	}
	// 弹窗开着时最近几局刷新了（首页卡一分钟读一次），那一局不在了
	old := h.Resp["run status"]
	h.Resp["run status"] = hiroapi.Result{OK: true, Data: []byte(`{"current":null,"recent":[]}`)}
	h.At = h.At.Add(2 * time.Minute)
	p.Starters(h)
	tt.Frame()
	if !tt.HasText("先选一种开始方式") {
		t.Errorf("选中的没了要清掉：%q", tt.Texts())
	}
	// 又读回来了：不能悄悄又选上（要人重选）
	h.Resp["run status"] = old
	h.At = h.At.Add(2 * time.Minute)
	p.Starters(h)
	tt.Frame()
	if !tt.HasText("再打一把 初 · 月村手毬") || !tt.HasText("先选一种开始方式") {
		t.Errorf("回来的那项不能自己又选上：%q", tt.Texts())
	}
}

// #248 复审 ⑤：勾着商店但没东西买，不算进「已选」（也不传 --items 里的 shop）。
func TestDailyShopCheckedNothingToBuyNotCounted(t *testing.T) {
	s := &state{skip: map[string]bool{}}
	if !s.taskOn("shop") || s.taskDoes("shop") {
		t.Fatalf("前提：勾着但不会做")
	}
	for _, t2 := range s.dailyChosen() {
		if t2.id == "shop" {
			t.Errorf("没东西买的商店不算已选")
		}
	}
	h := plugintest.New(map[string]string{})
	h.HomeDir = t.TempDir()
	tt := ui.NewTester(func(c *ui.Context) { s.dailyChecklist(c, h) }, 700, 1200)
	tt.Frame()
	if !tt.HasText("已选 6 / 8 项") {
		t.Errorf("勾着商店、没东西买、扭蛋不抽：6 项：%q", tt.Texts())
	}
}

// #248 复审 ②：只做几项时不传没勾的项的选项，确认卡先写「这次做」，只写做的项的选项。
func TestDailyItemsOnlyChosenOptions(t *testing.T) {
	s := &state{skip: map[string]bool{}, contestPick: 2, shopMode: 1, shopRefresh: true, gachaMode: 1}
	s.shopAP[0] = true
	for _, id := range []string{"assignment", "contest", "shop", "coin_gacha", "mission_reward", "club_reward"} {
		s.setTask(id, false)
	}
	got := strings.Join(s.dailyArgs(), " ")
	if got != "--items activity_funds,presents --shop off --coin-gacha off" {
		t.Errorf("没勾的项不传选项：%q", got)
	}
	h, p := host(), New()
	e, ok := p.Explain(h, hiroapi.Pending{Command: "hiro run start daily " + got})
	if !ok {
		t.Fatal("认不出")
	}
	if len(e.Rows) != 1 || e.Rows[0] != [2]string{"这次做", "活动费、礼物"} {
		t.Errorf("确认卡只写这次做的：%v", e.Rows)
	}
	// 全做（不带 --items）时先列会领的几项（11-30 critique P1-3），再照旧写竞赛、商店、扭蛋
	e, _ = p.Explain(h, hiroapi.Pending{Command: "hiro run start daily --contest-pick 2 --shop recommended --coin-gacha auto"})
	var keys []string
	for _, r := range e.Rows {
		keys = append(keys, r[0])
	}
	if strings.Join(keys, ",") != "会领,竞赛对手,金币商店,硬币扭蛋" || e.Rows[0][1] != "活动费、礼物、工作派遣、竞赛、任务奖励、社团" {
		t.Errorf("全做：%v", e.Rows)
	}
}

// #248 复审 ⑤：有任务在跑时首页卡写「任务进行中」，日常页「开始日常」不能点。
func TestLiveJobStartersAndDailyPanel(t *testing.T) {
	h, p := host(), New()
	h.HomeDir = t.TempDir()
	h.Live = "j9"
	st := p.Starters(h)
	if st[0].Action != "任务进行中，跑完再开始" || st[1].Action != "任务进行中，可先勾选" {
		t.Errorf("卡上要写任务进行中：%q %q", st[0].Action, st[1].Action)
	}
	tt := ui.NewTester(plugintest.PageView(p, h, "daily"), 900, 1400)
	tt.Frame()
	if !tt.HasText("开始日常") {
		t.Fatalf("日常页：%q", tt.Texts())
	}
	_ = plugintest.ClickButton(tt, "开始日常")
	tt.Frame()
	if len(h.RunArgs_) != 0 {
		t.Errorf("有任务在跑不能开始日常：%v", h.RunArgs_)
	}
}

// 11-30 界面美化：日常清单整行能点（点说明文字也能切换）；开始培育弹窗每项标「用 1 次培育」，主按钮写这一下做什么。
func TestDialogsPolish(t *testing.T) {
	_, tt, _ := dailyDialogOf(t, t.TempDir())
	if !tt.HasText("已选 6 / 8 项") {
		t.Fatalf("前提：%q", tt.Texts())
	}
	if err := tt.Click("一键领取礼物箱"); err != nil { // 礼物那一行的说明
		t.Fatal(err)
	}
	tt.Frame()
	if !tt.HasText("已选 5 / 8 项") {
		t.Errorf("点说明也要能切换：%q", tt.Texts())
	}

	h, p := host(), New()
	pt := produceDialog(t, h, p)
	n := 0
	for _, x := range pt.Texts() {
		if x == "用 1 次培育" {
			n++
		}
	}
	rows := map[string]bool{} // Texts 里每行名字出现两次（文字 + 无障碍标签），按名字去重
	for _, x := range pt.Texts() {
		if strings.HasPrefix(x, "再打一把 ") {
			rows[x] = true
		}
	}
	replays := len(rows)
	if replays == 0 || n != replays { // 只有再打一把标（接着打不另用培育次数，用户 11-30 定）
		t.Errorf("用 1 次培育只标在再打一把上：%d 个标签、%d 个再打一把 %q", n, replays, pt.Texts())
	}
	for _, c := range []struct{ pick, primary, has, not string }{
		{"再打一把 初 · 月村手毬", "再打一把", "会用掉 1 次培育", "不另用"},
		{"接着游戏里正在进行的培育", "接着打", "不另用培育次数", "会用掉"},
		{"选别的偶像", "去开局页", "", "培育次数"}, // 去开局页：两种说法都不写
	} {
		if err := plugintest.ClickButton(pt, c.pick); err != nil {
			t.Fatal(err)
		}
		pt.Frame()
		if !pt.HasText(c.primary) {
			t.Errorf("选 %s 后主按钮写 %q：%q", c.pick, c.primary, pt.Texts())
		}
		if (c.has != "" && !pt.HasText(c.has)) || pt.HasText(c.not) || (c.has == "" && pt.HasText("会用掉")) {
			t.Errorf("选 %s 后底部要有 %q、不要 %q：%q", c.pick, c.has, c.not, pt.Texts())
		}
	}
}

// countTexts 数一模一样的字出现几次。
func countTexts(tt *ui.Tester, s string) int {
	n := 0
	for _, x := range tt.Texts() {
		if x == s {
			n++
		}
	}
	return n
}

// #360 CodeRabbit：没有培育记录时不猜模式（返回空，界面拦下让人去开局页选）
func TestRecentProduceKindEmptyWithoutProduce(t *testing.T) {
	if got := recentProduceKind(nil); got != "" {
		t.Errorf("没有最近几局不能猜模式：%q", got)
	}
	if got := recentProduceKind([]plugin.Job{{Kind: "tower", StartedAt: 5}}); got != "" {
		t.Errorf("只有偶像之路也不能猜：%q", got)
	}
}
