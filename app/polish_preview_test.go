package main

import (
	"context"
	"encoding/json"
	"fmt"
	"image"
	"image/png"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/extplugin"
	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/shell"
)

// 界面美化（11-30，规程 digital-hiro/.temp/console-polish-20261130/GOAL.md）的全套离屏预览：
// 每个页面的每种主要状态，1280×800 和 960×640 各一张。设了 HIRO_PREVIEW_OUT 才画，PNG 不进仓库。
// 卡面图、游戏画面放 HIRO_PREVIEW_ASSETS（<asset>.webp|png|jpg、frame.jpg），游戏图不进仓库。
//
//	HIRO_PREVIEW_OUT=../.temp/polish/before HIRO_PREVIEW_ASSETS=<目录> go test -run TestPreviewPolish .
//	HIRO_PREVIEW_ONLY=home 只画名字带 home 的场景
func TestPreviewPolish(t *testing.T) {
	out := os.Getenv("HIRO_PREVIEW_OUT")
	if out == "" {
		t.Skip("没设 HIRO_PREVIEW_OUT")
	}
	t.Setenv("HIRO_CLI", "/usr/bin/true")                        // 环境当成装好了（向导场景另外设 WizardDone）
	t.Setenv("HIRO_MARKET_API", previewMarket(t)+"/api/plugins") // 插件市场用本机假服务，不连 gakumas.wiki
	only := os.Getenv("HIRO_PREVIEW_ONLY")
	for _, sc := range polishScenes() {
		if only != "" && !strings.Contains(sc.name, only) {
			continue
		}
		for _, sz := range [][2]int{{1280, 800}, {960, 640}} {
			img := renderPolishScene(t, sc, sz[0], sz[1])
			dir := filepath.Join(out, fmt.Sprintf("%dx%d", sz[0], sz[1]))
			_ = os.MkdirAll(dir, 0o755)
			f, err := os.Create(filepath.Join(dir, sc.name+".png"))
			if err != nil {
				t.Fatal(err)
			}
			if err := png.Encode(f, img); err != nil {
				t.Fatal(err)
			}
			f.Close()
		}
	}
}

// polishFx 是一个场景的假环境。
type polishFx struct {
	running    bool   // 有任务在跑（初 · 月村手毬）
	failed     bool   // 上一局出错
	gameOff    bool   // 游戏没连上
	noKey      bool   // 没填模型 Key
	wizardStep int    // >0：向导没走完，停在第 wizardStep-1 步
	chat       bool   // 对话模式
	empty      bool   // 库存、最近任务都空（刚装好）
	recent     string // 覆盖「run status」
	perm       string // 操作权限档（空 = 低风险自动）
}

type polishScene struct {
	name string
	fx   polishFx
	// do 在界面画好以后操作（切页、点按钮）；app、tt、settle 由框架给。
	do func(p *polishCtx)
}

type polishCtx struct {
	t      *testing.T
	app    *shell.App
	tt     *ui.Tester
	settle func()
}

func (p *polishCtx) open(plugin, route string) {
	p.app.OpenPanel(plugin, route)
	p.settle()
	p.settle()
}

func (p *polishCtx) click(text string) {
	if err := p.tt.Click(text); err != nil {
		p.t.Logf("点不到 %q：%v", text, err)
	}
	p.settle()
}

func polishScenes() []polishScene {
	home := func(p *polishCtx) { p.settle() }
	return []polishScene{
		// 首页四种状态
		{name: "home-1-firstrun", fx: polishFx{gameOff: true, noKey: true, empty: true}, do: home},
		{name: "home-2-idle", do: home},
		{name: "home-3-running", fx: polishFx{running: true}, do: home},
		{name: "home-4-failed", fx: polishFx{failed: true}, do: home},
		{name: "home-5-pending", fx: polishFx{perm: "ask"}, do: func(p *polishCtx) {
			p.app.RunArgs("领日常奖励", []string{"run", "start", "daily"})
			p.settle()
		}},
		{name: "home-6-gameoff", fx: polishFx{gameOff: true}, do: home},
		{name: "home-7-chatpending", do: func(p *polishCtx) { // 对话里的确认卡还在等：首页提醒去确认
			th := p.app.NewThread()
			th.Title = "帮我用手毬打一把初"
			th.Messages = append(th.Messages, &shell.Message{ID: "m1", Role: "agent", Cards: []plugin.Card{shell.ConfirmCard(hiroapi.Pending{ID: "p9", Command: "run start", Summary: "开一局「初」：月村手毬 · REGULAR", ExpiresAt: 4102444800})}})
			p.app.SetMode(shell.ModePages)
			p.settle()
		}},
		// 首页弹窗
		{name: "dialog-1-produce", do: func(p *polishCtx) { p.click("开始培育") }},
		{name: "dialog-1b-resume", do: func(p *polishCtx) { p.click("开始培育"); p.click("接着游戏里正在进行的培育") }}, // 底部文案在 1280 宽不折行（#265 审查）
		{name: "dialog-2-daily", do: func(p *polishCtx) { p.click("领日常奖励") }},
		// 开局 / 日常
		{name: "start-1-hajime", do: func(p *polishCtx) { p.open("start", "") }},
		{name: "daily-1", do: func(p *polishCtx) { p.open("start", "daily") }},
		// 编成方案、资料库
		{name: "plan-1", do: func(p *polishCtx) { p.open("plan", "") }},
		{name: "plan-2-empty", fx: polishFx{empty: true}, do: func(p *polishCtx) { p.open("plan", "") }},
		{name: "library-1-supports", do: func(p *polishCtx) { p.open("library", "") }},
		{name: "library-2-empty", fx: polishFx{empty: true}, do: func(p *polishCtx) { p.open("library", "") }},
		{name: "library-3-list", do: func(p *polishCtx) { p.open("library", "supports") }},
		{name: "library-4-scan", do: func(p *polishCtx) { p.open("library", "scan") }},
		{name: "library-5-search", do: func(p *polishCtx) { p.open("library", "search") }},
		{name: "library-6-list-empty", fx: polishFx{empty: true}, do: func(p *polishCtx) { p.open("library", "supports") }},
		// 运行状态
		{name: "status-1-running", fx: polishFx{running: true}, do: func(p *polishCtx) { p.open("cockpit", "") }},
		{name: "status-2-failed", fx: polishFx{failed: true}, do: func(p *polishCtx) { p.open("cockpit", "") }},
		{name: "status-3-idle", do: func(p *polishCtx) { p.open("cockpit", "") }},
		// 用量、存储空间、插件
		{name: "usage-1", do: func(p *polishCtx) { p.open("usage", "") }},
		{name: "usage-2-empty", fx: polishFx{empty: true}, do: func(p *polishCtx) { p.open("usage", "") }},
		{name: "storage-1", do: func(p *polishCtx) { p.open("settings", "storage") }},
		{name: "plugins-1", do: func(p *polishCtx) { p.open(extplugin.TabID, "installed") }},
		{name: "plugins-2-market", do: func(p *polishCtx) { p.open(extplugin.TabID, "market") }},
		{name: "plugins-3-detail", do: func(p *polishCtx) { p.open(extplugin.TabID, "market"); p.click("H.I.F 出牌顾问") }},
		{name: "plugins-4-perms", do: func(p *polishCtx) {
			p.open(extplugin.TabID, "market")
			p.click("H.I.F 出牌顾问")
			p.click("权限与接管")
		}},
		// 设置
		{name: "settings-1-general", do: func(p *polishCtx) { p.open("settings", "general") }},
		{name: "settings-2-model", do: func(p *polishCtx) { p.open("settings", "model") }},
		{name: "settings-3-game", do: func(p *polishCtx) { p.open("settings", "game") }},
		{name: "settings-4-env", do: func(p *polishCtx) { p.open("settings", "env") }},
		{name: "settings-5-reinstall", do: func(p *polishCtx) { p.open("settings", "env"); p.click("重装运行环境…") }}, // 重装前先确认（用户 11-30 定）
		// 向导
		{name: "wizard-2-connect", fx: polishFx{wizardStep: 2, gameOff: true, noKey: true}, do: home},
		{name: "wizard-4-model", fx: polishFx{wizardStep: 4, noKey: true}, do: home},
		{name: "wizard-5-scan", fx: polishFx{wizardStep: 5}, do: home},
		// AI 助手
		{name: "chat-1-welcome", fx: polishFx{chat: true}, do: func(p *polishCtx) { p.app.NewThread(); p.settle() }},
		{name: "chat-2-confirm", fx: polishFx{chat: true, perm: "ask"}, do: func(p *polishCtx) {
			p.app.NewThread()
			p.settle()
			p.app.RunArgs("帮我领日常奖励", []string{"run", "start", "daily"})
			p.settle()
		}},
		{name: "chat-3-running", fx: polishFx{chat: true, running: true}, do: func(p *polishCtx) { p.settle() }},
	}
}

func polishResp(fx polishFx, frame string, sprite func(string) string) func(args []string) hiroapi.Result {
	now := time.Now()
	ts := func(d time.Duration) int64 { return now.Add(-d).Unix() }
	okJSON := func(s string) hiroapi.Result { return hiroapi.Result{OK: true, Data: json.RawMessage(s)} }
	return func(args []string) hiroapi.Result {
		key := strings.Join(args, " ")
		switch {
		case strings.HasPrefix(key, "catalog lookup"):
			return okJSON(`{"items":{"i_card-skin-ttmr-3-0012":{"kind":"idols","name":"【Luna say maybe】月村手毬","rarity":"SSR","asset":"ttmr","attr":"Vo"},` +
				`"i_card-skin-fktn-3-0001":{"kind":"idols","name":"【学園生活】藤田ことね","rarity":"SSR","asset":"fktn","attr":"Da"}}}`)
		case strings.HasPrefix(key, "catalog sprite"):
			b, _ := json.Marshal(map[string]string{"path": sprite(args[2])})
			return okJSON(string(b))
		case key == "run status":
			if fx.recent != "" {
				return okJSON(fx.recent)
			}
			recent := fmt.Sprintf(`[{"id":"j5","kind":"hajime","state":"done","summary":"初 · 藤田ことね","started_at":%d,"ended_at":%d,"params":{"idol":"i_card-skin-fktn-3-0001","difficulty":"regular"}},`+
				`{"id":"j4","kind":"nia","state":"done","summary":"N.I.A · 月村手毬","started_at":%d,"params":{"idol":"i_card-skin-ttmr-3-0012","difficulty":"pro"}}]`, ts(26*time.Hour), ts(25*time.Hour), ts(50*time.Hour))
			if fx.empty {
				recent = `[]`
			}
			if fx.failed {
				recent = fmt.Sprintf(`[{"id":"j6","kind":"daily","state":"failed","summary":"领日常奖励","started_at":%d,"ended_at":%d,"reason":"礼物出错（ResumeBlocked: 回首页：60s 没完成）"}]`, ts(40*time.Minute), ts(39*time.Minute))
			}
			cur := "null"
			if fx.running {
				cur = fmt.Sprintf(`{"id":"j7","kind":"hajime","state":"running","summary":"开一局「初」REGULAR（月村手毬）","started_at":%d,"params":{"idol":"i_card-skin-ttmr-3-0012"}}`, ts(12*time.Minute))
			}
			return okJSON(fmt.Sprintf(`{"current":%s,"recent":%s}`, cur, recent))
		case strings.HasPrefix(key, "run events"):
			var ev []map[string]any
			if fx.failed {
				ev = []map[string]any{
					{"seq": 0, "t": ts(40 * time.Minute), "type": "start", "text": "领日常奖励"},
					{"seq": 1, "t": ts(40 * time.Minute), "type": "log", "text": "活動費：领了"},
					{"seq": 2, "t": ts(39 * time.Minute), "type": "log", "text": "礼物：回首页 60 秒没完成"},
					{"seq": 3, "t": ts(39 * time.Minute), "type": "failed", "reason": "礼物出错（ResumeBlocked: 回首页：60s 没完成）"},
				}
			} else {
				steps := [][3]string{{"EVENT_CHOICE", "rule", "选第 2 个选项（体力 +）"}, {"SELECT_DRINK", "deepseek", "画面没认出来，问了一下 LLM"}, {"SELECT_CARD", "gnrpa", "拿「アイドル宣言」，集中流核心"}, {"ACTION_SELECT", "gnrpa", "声乐课「レッスン」：声乐离上限还差 210"}, {"CONSULT", "gnrpa", "P 点数 241：买「青汁」，下周考试前回体力"}}
				for i, s := range steps {
					ev = append(ev, map[string]any{"seq": i, "t": ts(time.Duration(len(steps)-i) * 90 * time.Second), "type": "step", "step": i + 1, "turn": 5 + i, "turns": 13, "page": s[0], "source": s[1], "text": s[2], "frame": frame})
				}
			}
			state := "running"
			switch {
			case fx.failed:
				state = "failed"
			case !fx.running:
				state = "done"
			}
			b, _ := json.Marshal(map[string]any{"state": state, "events": ev})
			return okJSON(string(b))
		case key == "info summary":
			if fx.empty {
				return okJSON(`{"account":{},"kinds":{}}`)
			}
			return okJSON(`{"account":{"plv":65,"ap":87,"ap_max":100},"kinds":{"supports":{"count":88,"scanned_at":"2026-11-29 21:10:00"},"memories":{"count":156,"scanned_at":"2026-11-29 20:00:00"},"idols":{"count":42,"scanned_at":"2026-11-29 10:00:00"}}}`)
		case strings.HasPrefix(key, "info supports"):
			if fx.empty {
				return okJSON(`{"kind":"supports","scanned_at":null,"complete":null,"items":[],"hint":"还没扫过支援卡：点「扫描」读一遍"}`)
			}
			return okJSON(`{"kind":"supports","scanned_at":"2026-11-29 21:10:00","complete":true,"total":3,"items":[` +
				`{"id":"s_card-2-0001","name":"一緒に行こう！","rarity":"SSR","attr":"Vo","level":50},{"id":"s_card-3-0012","name":"放課後の約束","rarity":"SSR","attr":"Da","level":45},{"id":"s_card-3-0027","name":"止まらないドキドキ","rarity":"SR","attr":"Vi","level":40}]}`)
		case key == "plan show":
			if fx.empty {
				return hiroapi.Result{OK: false, Error: &hiroapi.CliError{Code: "no_plan", Message: "尚未生成编成方案"}} // 和 CLI 一样（cmd_plan.py）
			}
			return okJSON(`{"created":"2026-11-29 20:00","idol":{"id":"i_card-skin-ttmr-3-0012","name":"月村手毬"},"main_attr":"Vo","support":{"set":2,"own":[{"id":"s_card-2-0001","name":"一緒に行こう！","attr":"Vo","level":50,"why":["Vo 主力"]},{"id":"s_card-3-0012","name":"放課後の約束","attr":"Vo","level":50,"why":["集中"]},{"id":"s_card-3-0027","name":"止まらないドキドキ","attr":"Da","level":45,"why":[]},{"id":"s_card-3-0044","name":"集中タイム","attr":"Vo","level":60,"why":[]},{"id":"s_card-3-0070","name":"光に向かって","attr":"Vi","level":50,"why":[]}],"rental":{"id":"s_card-3-0000","name":"あなたにも作ってあげる！","attr":"Vo","estimated":true}},"memory":{"set":1,"chosen":[{"name":"アイドル宣言","upgrade":1,"timing":"start"},{"name":"成長痛","upgrade":0,"timing":"mid"},{"name":"仕切り直し","upgrade":1,"timing":"mid"},{"name":"輝くキミへ","upgrade":1,"timing":"final"}]},"notes":["主属性按初定 Vo"]}`)
		case strings.HasPrefix(key, "info idols"):
			return okJSON(`{"items":[{"id":"i_card-skin-ttmr-3-0012","name":"【Luna say maybe】月村手毬","rarity":"SSR"},{"id":"i_card-skin-fktn-3-0001","name":"【学園生活】藤田ことね","rarity":"SSR"}]}`)
		case strings.HasPrefix(key, "usage monthly"):
			if fx.empty {
				return okJSON(`{"rows":[],"totals":{"calls":0,"total":0,"cost":{}}}`)
			}
			return okJSON(`{"rows":[{"key":"2026-11","calls":412,"total":6120000,"cost":{"CNY":3.24},"models":[{"provider":"deepseek","model":"deepseek-flash","calls":398,"total":6010000,"cost":{"CNY":3.24}}]}],"totals":{"calls":412,"total":6120000,"cost":{"CNY":3.24}},"prices_checked":"2026-11-25"}`)
		case strings.HasPrefix(key, "usage daily"):
			if fx.empty {
				return okJSON(`{"rows":[],"totals":{"calls":0,"total":0,"cost":{}}}`)
			}
			return okJSON(`{"rows":[{"key":"2026-11-29","calls":41,"total":612000,"cost":{"CNY":0.38}}],"totals":{"calls":41,"total":612000,"cost":{"CNY":0.38}},"prices_checked":"2026-11-25"}`)
		case strings.HasPrefix(key, "usage recent"):
			if fx.empty {
				return okJSON(`{"jobs":[]}`)
			}
			return okJSON(`{"jobs":[{"job":"20261129-071500-aaaa","kind":"hajime","summary":"初 · 藤田ことね","calls":14,"total":208000,"cost":{"CNY":0.13}},{"job":"20261128-220000-cccc","kind":"nia","summary":"N.I.A · 月村手毬","calls":31,"total":402000,"cost":{"CNY":0.27}}],"prices_checked":"2026-11-25"}`)
		case strings.HasPrefix(key, "storage usage"):
			// 和 hiro storage usage 一样的结构（categories / jobs）；两局 7 天前的，预览里看得到「清理 7 天前的截图」
			return okJSON(fmt.Sprintf(`{"home":"/Users/you/Library/Application Support/hiro","total":1830000000,`+
				`"categories":[{"id":"shots","bytes":1500000000},{"id":"logs","bytes":120000000},{"id":"cache","bytes":150000000},{"id":"review","bytes":30000000},{"id":"record","bytes":20000000},{"id":"other","bytes":10000000}],`+
				`"jobs":[{"id":"20261128-200000-aaaa","kind":"hajime","state":"done","summary":"初 · 藤田ことね","started_at":%d,"ended_at":%d,"running":false,"resumable":false,"shots":480000000,"shot_count":1900,"record":4000000,"review":2400000,"total":486400000},`+
				`{"id":"20261119-210000-bbbb","kind":"hif","state":"done","summary":"H.I.F · 篠澤広","started_at":%d,"ended_at":%d,"running":false,"resumable":false,"shots":520000000,"shot_count":2100,"record":5000000,"review":2600000,"total":527600000},`+
				`{"id":"20261110-090000-cccc","kind":"daily","state":"done","summary":"领日常奖励","started_at":%d,"ended_at":%d,"running":false,"resumable":false,"shots":3000000,"shot_count":16,"record":10000,"review":0,"total":3010000}]}`,
				ts(2*24*time.Hour), ts(2*24*time.Hour-time.Hour), ts(11*24*time.Hour), ts(11*24*time.Hour-time.Hour), ts(20*24*time.Hour), ts(20*24*time.Hour-10*time.Minute)))
		case strings.HasPrefix(key, "doctor"):
			if fx.gameOff {
				return okJSON(`{"items":[{"id":"platform","ok":false,"detail":"学マス（PlayCover）：没找到游戏窗口"}]}`)
			}
			return okJSON(`{"items":[{"id":"platform","ok":true,"detail":"学マス（PlayCover）：已连上"}]}`)
		case strings.HasPrefix(key, "game screen"):
			if frame == "" || fx.gameOff {
				return hiroapi.Result{OK: false, Error: &hiroapi.CliError{Code: "unavailable", Message: "连不上游戏：找不到游戏窗口"}}
			}
			return okJSON(fmt.Sprintf(`{"path":%q,"width":720,"height":1280}`, frame))
		case strings.HasPrefix(key, "run start daily"):
			d, _ := json.Marshal(map[string]any{"pending": map[string]any{"id": "p1", "command": "run start", "summary": "领日常奖励", "expires_at": 4102444800, "access": "daily",
				"args": map[string]any{"kind": "daily", "shop": "off", "coin_gacha": "off"}}})
			p := &hiroapi.Pending{ID: "p1", Command: "run start", Summary: "领日常奖励", ExpiresAt: 4102444800, Args: map[string]any{"kind": "daily", "shop": "off", "coin_gacha": "off"}}
			return hiroapi.Result{OK: true, Data: d, Exit: hiroapi.PendingExit, Pending: p}
		}
		return okJSON(`{}`)
	}
}

func renderPolishScene(t *testing.T, sc polishScene, w, h int) image.Image {
	assets := os.Getenv("HIRO_PREVIEW_ASSETS")
	sprite := func(asset string) string {
		for _, ext := range []string{".webp", ".png", ".jpg"} {
			if p := filepath.Join(assets, asset+ext); assets != "" && exists(p) {
				return p
			}
		}
		return ""
	}
	frame := ""
	if p := filepath.Join(assets, "frame.jpg"); assets != "" && exists(p) {
		frame = p
	}
	fx := sc.fx
	resp := polishResp(fx, frame, sprite)
	home := t.TempDir()
	a := &Assistant{Home: home, Keys: fileKeys{Path: filepath.Join(home, "model-keys.json")}}
	st := Settings{Provider: "deepseek", Model: "deepseek-flash", WizardDone: fx.wizardStep == 0, Permission: fx.perm}
	if fx.wizardStep > 0 {
		st.WizardStep = fx.wizardStep - 1
	}
	if fx.chat {
		st.OpenIn = "chat"
	}
	key := "sk-preview-not-real"
	if fx.noKey {
		key = ""
	}
	_ = a.Save(st, key)
	run := &shell.SyncRunner{}
	app := buildApp(appDeps{Home: home, Call: func(_ context.Context, args []string) hiroapi.Result { return resp(args) },
		Assistant: a, Bootstrap: &Bootstrap{Home: home, Hiro: &Hiro{}}, Run: run, Ready: func(context.Context) bool { return true }})
	tt := ui.NewTester(app.View, w, h)
	tt.SetScale(2)
	settle := func() {
		for i := 0; i < 8; i++ {
			tt.Frame()
			if run.Drain() == 0 {
				break
			}
		}
		tt.Frame()
	}
	settle()
	app.PollJobs()
	settle()
	settle()
	sc.do(&polishCtx{t: t, app: app, tt: tt, settle: settle})
	app.PollJobs()
	settle()
	return tt.Image()
}

// previewMarket 是预览用的假插件市场（目录 + 详情）。
func previewMarket(t *testing.T) string {
	t.Helper()
	entry := func(id, name, desc, author, cat, tier string, avg float64, n, dl int, extra string) string {
		return fmt.Sprintf(`{"id":%q,"name":%q,"description":%q,"author":%q,"category":%q,"tier":%q,"version":"1.2.0",
"updated":"2026-12-06T10:00:00Z","sha256":"00","size":1,"rating":{"avg":%v,"count":%d},"downloads":%d,
"manifest":{"id":%q,"name":%q,"version":"1.2.0","acts":["run start daily"]%s}}`, id, name, desc, author, cat, tier, avg, n, dl, id, name, extra)
	}
	list := []string{
		entry("hif-advisor", "H.I.F 出牌顾问", "按社区攻略给 H.I.F 考试出牌", "matto", "exam", "official", 4.6, 23, 1234,
			`,"uses_hidden":false,"contributes":{"advisors":[{"kind":"exam_advisor","modes":["hif","nia"]}]}`),
		entry("produce-route", "育成路线规划", "按偶像和支援卡排一条育成路线", "alice", "produce", "community", 4.2, 8, 312,
			`,"contributes":{"advisors":[{"kind":"produce_advisor","modes":["hajime"],"pages":["lesson"]}]}`),
		entry("ocr-patch", "画面读数补丁", "修正几个界面上的数字读错", "bob", "source", "community", 3.9, 5, 88, ""),
		entry("live-board", "实时数据面板", "对局时在侧栏显示分数曲线", "carol", "tools", "community", 0, 0, 12, ""),
	}
	catalog := `{"plugins":[` + strings.Join(list, ",") + `],"blocked":[]}`
	readme := "# H.I.F 出牌顾问\n\n按社区攻略的打法给每回合出牌建议。\n\n## 用法\n\n- 装上并同意后，在「权限与接管」里打开 H.I.F 的考试出牌\n- 对局里照常开始，出牌由插件给\n\n## 说明\n\n只用画面上看得到的信息，不读种子。"
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch strings.TrimPrefix(r.URL.Path, "/api/plugins") {
		case "", "/":
			_, _ = w.Write([]byte(catalog))
		default:
			_, _ = fmt.Fprintf(w, `{"readme":%q,"versions":[{"version":"1.2.0","uploaded":"2026-12-06T10:00:00Z","notes":"N.I.A 也能接管","status":"approved"},`+
				`{"version":"1.1.0","uploaded":"2026-11-28T10:00:00Z","notes":"第一个上架版本","status":"approved"}]}`, readme)
		}
	}))
	t.Cleanup(srv.Close)
	return srv.URL
}
