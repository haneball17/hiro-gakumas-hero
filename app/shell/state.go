// Package shell 是初星助手的主界面：侧栏、对话、输入框、确认卡、侧边面板（设计稿 §4、§6）。
package shell

import (
	"context"
	"fmt"
	"log"
	"runtime/debug"

	"encoding/json"
	"github.com/egoist/mygo/ui"
	"strings"
	"sync/atomic"
	"time"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/usagelog"
)

// Turn 是交给 agent 的一句历史。
type Turn struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

// Reply 是 agent 这一轮的回答。
type Reply struct {
	Text  string
	Cards []plugin.Card
}

// Asker 问 agent 一句：extra 是这一轮的「现在的情况」，onTool 在每次调工具时被调用（可能在后台 goroutine）。
type Asker func(ctx context.Context, history []Turn, text, extra string, onTool func(name, summary string)) (Reply, error)

// StartPreviewer 先交给界面待确认记录，再返回考试检查结果。
type StartPreviewer func(ctx context.Context, args []string, onPending func(hiroapi.Pending)) hiroapi.Result

// Deps 是 shell 用到的外部东西，测试里全换成假的。
type Deps struct {
	PreviewStart StartPreviewer

	Call    hiroapi.Caller
	Ask     Asker // nil：没配模型，只能用快捷按钮和 "/" 命令
	Threads ThreadStore
	Run     Runner
	Home    string
	Now     func() time.Time
	// HasModel 是现在配没配模型（设置改了随时变）；nil 时看 Ask 是否为 nil。
	HasModel func() bool
	// Notice 是首页顶部要提醒的一句话（程序和界面版本不一致等，G5）；nil 或 "" 不画。
	Notice func() string
	// Gate 画在主界面之前（第一次使用）：返回 true 表示它画了整个窗口。
	Gate func(c *ui.Context, h plugin.Host) bool
	// Permission 是用户选的操作权限档（PermAsk / PermRead / …）；nil 或空是「允许读操作」。
	Permission func() string
	// MemorySlices：设置里「回忆按片扫描」开了没有（D10 缺省开；关着时首次进入照旧逐项扫三种，#116 审查重要 5）。nil = 关。
	MemorySlices func() bool
	// SetPermission 存新的档位（存成 all 时也记下「确认过」）；nil 时输入框里只显示、不能换。
	SetPermission func(level string) error
	// AssistantOn / SetAssistant：设置里「通用助手」开没开、改开关（设计 2026-12-04「两种模式」）；输入框旁的快速开关用，nil 时不画。
	AssistantOn  func() bool
	SetAssistant func(on bool) error
	// AllowAllConfirmed 是第一次切到「允许所有行为」时的二次确认做过没有（只弹一次）。
	AllowAllConfirmed func() bool
	// AfterRun 是确认卡上「做完后」那一行（「跑完关游戏」开着时写会关游戏、之后要手动开，#123 review）；nil 或 "" 不写。
	AfterRun func() string
	// OpenIn 是打开时进哪种界面：ModeChat = 问 AI（对话），其余 = 页面模式（缺省，用户 11-26 定）。
	// nil = 对话界面（没接设置的老用法和测试）。
	OpenIn func() string
}

// App 是主界面的全部状态。只在界面线程里改。
type App struct {
	d       Deps
	reg     *plugin.Registry
	threads []*Thread
	cur     *Thread
	busy    bool
	tools   []string // 这一轮已调过的工具（回复到之前先显示）
	ctx     context.Context

	input string
	ui    viewState
	// confirmAll 是输入框里切到「允许所有行为」时的二次确认框开着。
	confirmAll bool
	// permErr 是上次换操作权限没存上的原因。
	permErr        string
	panelSession   uint64
	pageSessionKey string // 页面模式里上一次算 PanelSession 时显示的插件页（插件 + 路由）

	jobs        map[string]*plugin.JobView
	live        string          // 活着的任务编号
	recent      []plugin.Job    // 最近结束的几个任务（新的在前；首页的「上一局」「最近」用）
	recentOK    bool            // 读到过一次 run status
	homeSeen    map[string]bool // 首页上点过「知道了」的出错任务
	polling     bool
	hidden      atomic.Bool // 窗口隐藏（轮询降速）
	busyJobs    atomic.Bool // 有活任务或没读过的任务（每秒查；否则 5 秒）
	notified    map[string]bool
	autoFixJobs map[string]bool    // 出错自动分析的修复卡按权限档自动开始的任务（它再出错时不再自动开始，防循环）
	analysisOf  map[string]*Thread // 任务编号 → 自动分析新建的「出错分析」对话（首页出错卡上的「看 AI 分析」用）
	ended       map[string]bool    // 已调过 OnJobEnd 的局
	started     map[string]bool    // 本会话里从确认卡开的局

	// 页面模式（11-26 用户定：缺省进页面，「问 AI」是侧栏一项，进去是原来的对话界面）
	mode   string  // ModePages / ModeChat
	pages  *Thread // 页面模式里按「发起」的记录（不进对话列表、不存盘）：确认卡、对局卡、结果都挂在这里，复用对话里的确认 / 自动开始 / 通知
	toasts []ui.Toast
}

// 界面模式。
const (
	ModePages = "pages"
	ModeChat  = "chat"
)

// PagesThreadID 是页面模式那条隐藏记录的编号。
const PagesThreadID = "pages"

// New 建主界面，读出已存的对话。
func New(d Deps, reg *plugin.Registry) *App {
	if d.Now == nil {
		d.Now = time.Now
	}
	a := &App{d: d, reg: reg, ctx: context.Background(), mode: ModePages}
	if d.OpenIn == nil || d.OpenIn() == ModeChat {
		a.mode = ModeChat
	}
	a.pages = &Thread{ID: PagesThreadID, Title: "页面", Messages: []*Message{}}
	a.threads = loadThreads(d.Threads)
	if len(a.threads) > 0 {
		a.cur = a.threads[0]
	}
	return a
}

// Registry 是插件注册表。
func (a *App) Registry() *plugin.Registry { return a.reg }

// Threads 是全部对话（新的在前）。
func (a *App) Threads() []*Thread { return a.threads }

// Current 是当前对话（可能为 nil）。
func (a *App) Current() *Thread { return a.cur }

// Busy 是不是在等 agent 回复。
func (a *App) Busy() bool { return a.busy }

// Pending 是有确认卡在等（当前对话 / 页面记录），或有确认 / 取消正在发（#138 review）。
func (a *App) Pending() bool {
	if len(a.ui.resolving) > 0 || a.ui.starting > 0 {
		return true
	}
	// 所有对话（不只当前这个）和页面记录里还在等的确认卡都算（CodeRabbit #138 / #197：切到别的对话后，原对话的卡被漏看）
	// 出错自动分析给的修复卡不算（12-07 用户：自动分析不能堵住修复 / 人工重试的主链路）：它在后台「出错分析」对话里等玩家点，
	// 玩家可能根本没打开那个对话；算进来会把资料库 / 开局页的按钮全锁住。玩家点它时服务照样只许一个任务在跑
	for _, t := range a.allThreads() {
		for _, m := range t.Messages {
			for _, card := range m.Cards {
				if fix, _ := card["analysisFix"].(bool); fix {
					continue
				}
				if a.waiting(card) {
					return true
				}
			}
		}
	}
	return false
}

// PendingTools 是这一轮已经调过的工具（等回复时显示）。
func (a *App) PendingTools() []string { return a.tools }

// NewThread 开一个新对话（不存，直到第一句话）。
func (a *App) NewThread() *Thread {
	if a.cur != nil && len(a.cur.Messages) == 0 {
		return a.cur
	}
	t := &Thread{ID: uid("t", a.d.Now()), Title: "新对话", Messages: []*Message{}, UpdatedAt: a.d.Now().UnixMilli()}
	a.threads = append([]*Thread{t}, a.threads...)
	a.cur = t
	return t
}

// Select 切到某个对话。
func (a *App) Select(id string) {
	for _, t := range a.threads {
		if t.ID == id {
			a.cur = t
			return
		}
	}
}

// DeleteThread 删一个对话。
func (a *App) DeleteThread(id string) {
	for i, t := range a.threads {
		if t.ID == id {
			a.threads = append(a.threads[:i], a.threads[i+1:]...)
			_ = a.d.Threads.Delete(id)
			if a.cur == t {
				a.cur = nil
				if len(a.threads) > 0 {
					a.cur = a.threads[0]
				}
			}
			return
		}
	}
}

func (a *App) ensureThread() *Thread {
	if a.cur == nil {
		return a.NewThread()
	}
	return a.cur
}

func (a *App) add(role, text string, cards []plugin.Card) *Message {
	t := a.ensureThread()
	if cards == nil {
		cards = []plugin.Card{}
	}
	m := &Message{ID: uid("m", a.d.Now()), Role: role, Text: text, Cards: cards, At: a.d.Now().UnixMilli()}
	if role == "user" && len(t.Messages) == 0 {
		t.Title = titleFrom(text)
	}
	t.Messages = append(t.Messages, m)
	t.UpdatedAt = m.At
	if t == a.pages && role == "agent" {
		a.toastFor(text, cards)
	}
	// 同一条回复里还有在等的选择卡（还没选偶像）时，确认卡不自动开始（CodeRabbit #79）
	choosing := false
	for _, c := range cards {
		if c["type"] == "choice" && c["status"] == "waiting" {
			choosing = true
		}
	}
	for _, c := range cards {
		if !choosing {
			a.autoStart(m, c)
		}
	}
	// 最近用过的对话排到最前
	for i, x := range a.threads {
		if x == t && i > 0 {
			copy(a.threads[1:i+1], a.threads[:i])
			a.threads[0] = t
		}
	}
	return m
}

func (a *App) save(t *Thread) {
	if t == nil || t == a.pages || len(t.Messages) == 0 {
		return
	}
	// 占位消息（Pending）不存盘：重开程序后不能永远停在「分析中」
	saved := *t
	saved.Messages = make([]*Message, 0, len(t.Messages))
	for _, m := range t.Messages {
		if !m.Pending {
			saved.Messages = append(saved.Messages, m)
		}
	}
	if len(saved.Messages) == 0 {
		return
	}
	b, err := json.Marshal(&saved)
	if err == nil {
		_ = a.d.Threads.Save(t.ID, b)
	}
}

func history(t *Thread) []Turn {
	var out []Turn
	for _, m := range t.Messages {
		text := strings.TrimSpace(m.Text)
		if text == "" || m.Pending {
			continue
		}
		role := "user"
		if m.Role == "agent" {
			role = "assistant"
			// N152（12-02/03 Mac 探索）：历史里助手那一轮只剩「请确认以下操作：」，看不出背后调了工具、出了确认卡；
			// 模型偶尔照抄这句、不调工具，界面只有一句话没有卡。确认卡那一轮写明发过什么；只有这句、没有卡的不进历史
			note := confirmNote(m.Cards)
			if note == "" && askConfirm.MatchString(text) && strings.TrimSpace(askConfirm.ReplaceAllString(text, "")) == "" {
				continue
			}
			if note != "" {
				text += "\n" + note
			}
		}
		out = append(out, Turn{Role: role, Content: text})
	}
	return out
}

// confirmNote：这一轮出过的确认卡，写成给模型看的一句（「（已调用工具发起任务、弹出确认卡：…）」）；没有确认卡返回空。
func confirmNote(cards []plugin.Card) string {
	var names []string
	for _, c := range cards {
		if c["type"] != "confirm" {
			continue
		}
		name := "任务"
		if pm := pendingMap(c["pending"]); pm != nil {
			if s, _ := pm["summary"].(string); strings.TrimSpace(s) != "" {
				name = strings.SplitN(strings.TrimSpace(s), "\n", 2)[0]
			}
		}
		names = append(names, "「"+name+"」")
	}
	if len(names) == 0 {
		return ""
	}
	return "（已调用工具发起任务、弹出确认卡：" + strings.Join(names, "、") + "）"
}

func (a *App) hasModel() bool {
	if a.d.Ask == nil || !a.assistantOn() { // 关了「通用助手」：界面按没有模型处理（终审 M1）
		return false
	}
	return a.d.HasModel == nil || a.d.HasModel()
}

// AssistantOffText 是关掉「通用助手」时的回答（设计 2026-12-04）。
const AssistantOffText = "通用助手已关闭，暂不能自由对话。可使用上方快捷按钮、/ 命令，或前往「设置 → AI 模型」打开「通用助手」。"

// assistantOn：设置里「通用助手」开着（没接这项设置时当开着）。
func (a *App) assistantOn() bool { return a.d.AssistantOn == nil || a.d.AssistantOn() }

// NoModelText 是没配模型时的回答。
const NoModelText = "尚未配置 AI 模型，暂无法自由对话。可使用上方快捷按钮、/ 命令，或前往「设置 → AI 模型」配置。"

// Send 发一句话：配了模型交给 agent，没配就提示。
func (a *App) Send(text string) {
	text = strings.TrimSpace(text)
	if text == "" || a.busy {
		return
	}
	t := a.ensureThread()
	hist := history(t)
	a.add("user", text, nil)
	if !a.hasModel() {
		msg := NoModelText
		if !a.assistantOn() {
			msg = AssistantOffText
		}
		a.add("agent", msg, nil)
		a.save(t)
		return
	}
	a.save(t)
	a.busy, a.tools = true, nil
	ask, run, reg := a.d.Ask, a.d.Run, a.reg
	snap := a.snapshotHost()
	a.d.Run.Go(func() func() {
		extra := plugin.Gather(a.ctx, reg, snap, a.d.Now(), plugin.ContextTimeout)
		var tools []string
		// 对话 id 放进 ctx：对话助手记用量时按对话归账
		reply, err := safeAsk(ask, usagelog.WithThread(a.ctx, t.ID), hist, text, extra, func(name, summary string) {
			line := name
			if summary != "" {
				line += " · " + summary
			}
			tools = append(tools, line)
			cp := append([]string{}, tools...)
			run.Post(func() { a.tools = cp })
		})
		return func() {
			a.busy, a.tools = false, nil
			if err != nil {
				m := a.addTo(t, "agent", "", []plugin.Card{errorCardFor(err, text)})
				m.Tools = tools
			} else {
				m := a.addTo(t, "agent", reply.Text, tidyCards(reply.Cards))
				m.Tools = tools
			}
			a.save(t)
		}
	})
}

// addTo 往指定对话加消息（回复回来时用户可能已经切到别的对话）。
func (a *App) addTo(t *Thread, role, text string, cards []plugin.Card) *Message {
	cur := a.cur
	a.cur = t
	m := a.add(role, text, cards)
	a.cur = cur
	return m
}

// RunArgs 直接跑一条工具层命令（快捷按钮、没配模型时），结果做成卡片；label 记成用户说的话。
func (a *App) RunArgs(label string, args []string) { a.runArgs(label, args, nil) }

// runArgs 同 RunArgs；done（可以是 nil）在结果回到界面线程后调，带上这次命令成没成。
func (a *App) runArgs(label string, args []string, done func(ok bool)) {
	a.runArgsIn(a.actionThread(), label, args, done)
}

// runArgsIn 同 runArgs，只是写到指定的记录 t（页面上发起的卡在对话界面弹出来时，结果仍回页面记录）。
func (a *App) runArgsIn(t *Thread, label string, args []string, done func(ok bool)) {
	a.addTo(t, "user", label, nil)
	a.save(t)
	finish := func(r hiroapi.Result) {
		a.addTo(t, "agent", "", CardsFor(r))
		if done != nil {
			done(r.OK)
		}
		a.save(t)
	}
	// 页面开局先展示确认卡，后台检查完成后放行确认。
	if t == a.pages && a.d.PreviewStart != nil && len(args) >= 2 && args[0] == "run" && args[1] == "start" {
		a.d.Run.Go(func() func() {
			var card plugin.Card
			var message *Message
			r := a.d.PreviewStart(a.ctx, args, func(p hiroapi.Pending) {
				a.d.Run.Post(func() {
					card = ConfirmCard(p)
					card["examCheck"] = examCheck{blocked: true, text: "正在检查考试出牌算法…"}
					message = a.addTo(t, "agent", "", []plugin.Card{card})
				})
			})
			a.d.Run.Post(func() {
				if card == nil {
					finish(r)
					return
				}
				var data struct {
					Warning *string `json:"exam_warning"`
				}
				ready := r.OK && r.Decode(&data) == nil && data.Warning != nil
				if a.waiting(card) {
					if ready {
						card["examCheck"] = examCheck{text: *data.Warning, warn: true}
						a.autoStart(message, card)
					} else {
						card["examCheck"] = examCheck{blocked: true, text: "考试出牌算法检查未完成，请取消后重试。", warn: true}
					}
				}
				if done != nil {
					done(ready)
				}
			})
			return nil
		})
		return
	}
	call := a.d.Call
	a.d.Run.Go(func() func() {
		r := call(a.ctx, args)
		return func() { finish(r) }
	})
}

// ---- plugin.Host ----

// Call 调工具层。
func (a *App) Call(ctx context.Context, args []string) hiroapi.Result { return a.d.Call(ctx, args) }

// Go 在后台跑。
func (a *App) Go(work func() func()) { a.d.Run.Go(work) }

// Ask 以用户身份发一句话（页面模式里点了这类按钮：转到「问 AI」再发）。
func (a *App) Ask(text string) {
	if a.mode != ModeChat {
		a.SetMode(ModeChat)
	}
	a.Send(text)
}

// Post 以初星助手的身份加一条消息（页面模式里变成提示条；确认卡弹出确认框）。
func (a *App) Post(text string, card plugin.Card) {
	t := a.actionThread()
	var cards []plugin.Card
	if card != nil {
		cards = []plugin.Card{card}
	}
	a.addTo(t, "agent", text, cards)
	a.save(t)
}

// Home 是 HIRO_HOME。
func (a *App) Home() string { return a.d.Home }

// Now 是现在。
func (a *App) Now() time.Time { return a.d.Now() }

// RunArgs 以用户身份跑一条命令（见上面）；这里满足 plugin.Host。
var _ plugin.Host = (*App)(nil)

// OpenPanel 在侧边面板打开某插件的某页；页面模式里是切到那一页。
func (a *App) OpenPanel(pluginID, route string) {
	if a.mode != ModeChat {
		a.ui.pagePlugin, a.ui.pageRoute = pluginID, route
		return
	}
	if !a.ui.panelOpen || a.ui.panelPlugin != pluginID || a.ui.panelRoute != route {
		a.panelSession++
	}
	a.ui.panelOpen, a.ui.panelPlugin, a.ui.panelRoute = true, pluginID, route
}

// PanelSession identifies the current opening of the right-hand panel, or zero when closed.
// 页面模式里插件页画在主区（不走右侧面板）：正在显示的插件页也算一次「打开」，换页（插件或路由变了）就换一个编号，
// 不然扩展插件的页面在缺省的页面模式里一直是空白（PanelSession 为 0 时 extplugin 不画）。
func (a *App) PanelSession() uint64 {
	if a.mode != ModeChat {
		if a.ui.pagePlugin == "" {
			a.pageSessionKey = "" // 回到首页：再进同一页算重新打开，换编号（CodeRabbit #85）
			return 0
		}
		if key := a.ui.pagePlugin + "\x00" + a.ui.pageRoute; key != a.pageSessionKey {
			a.panelSession++
			a.pageSessionKey = key
		}
		return a.panelSession
	}
	a.pageSessionKey = ""
	if !a.ui.panelOpen {
		return 0
	}
	return a.panelSession
}

// snapHost 是给后台线程用的宿主：任务数据是界面线程上拍下的快照；会改界面状态的动作都排回界面线程。
type snapHost struct {
	a       *App
	jobs    map[string]*plugin.JobView
	live    string
	chat    map[string]bool
	busy    bool
	pending bool
}

// snapshotHost 在界面线程上拍一份快照（算上下文时用，免得后台读到正在改的 map）。
func (a *App) snapshotHost() plugin.Host {
	jobs := make(map[string]*plugin.JobView, len(a.jobs))
	for id, v := range a.jobs {
		jobs[id] = v.Copy()
	}
	chat := map[string]bool{}
	for id := range a.jobs {
		chat[id] = a.ChatJob(id)
	}
	return &snapHost{a: a, jobs: jobs, live: a.live, chat: chat, busy: a.busy, pending: a.Pending()}
}

func (s *snapHost) Call(ctx context.Context, args []string) hiroapi.Result {
	return s.a.d.Call(ctx, args)
}
func (s *snapHost) Go(work func() func()) { s.a.d.Run.Go(work) }
func (s *snapHost) Ask(text string)       { s.a.d.Run.Post(func() { s.a.Send(text) }) }
func (s *snapHost) Post(text string, card plugin.Card) {
	s.a.d.Run.Post(func() { s.a.Post(text, card) })
}
func (s *snapHost) RunArgs(label string, args []string) {
	s.a.d.Run.Post(func() { s.a.RunArgs(label, args) })
}
func (s *snapHost) OpenPanel(id, route string) { s.a.d.Run.Post(func() { s.a.OpenPanel(id, route) }) }
func (s *snapHost) ClosePanel()                { s.a.d.Run.Post(s.a.ClosePanel) }
func (s *snapHost) Job(id string) *plugin.JobView {
	if v, ok := s.jobs[id]; ok {
		return v
	}
	return &plugin.JobView{}
}
func (s *snapHost) LiveJob() string        { return s.live }
func (s *snapHost) Busy() bool             { return s.busy }
func (s *snapHost) Pending() bool          { return s.pending }
func (s *snapHost) ChatJob(id string) bool { return s.chat[id] }
func (s *snapHost) Home() string           { return s.a.d.Home }
func (s *snapHost) Now() time.Time         { return s.a.d.Now() }

// safeAsk 调对话助手；它 panic 时转成错误返回（#121 review）：SafeWork 接住 panic 后不会执行更新回调，
// Send 设的 busy 就永远清不掉，之后再也发不了消息。转成错误后照常走错误卡（带「再试一次」）。
func safeAsk(ask Asker, ctx context.Context, hist []Turn, text, extra string, onTool func(name, summary string)) (reply Reply, err error) {
	defer func() {
		if r := recover(); r != nil {
			log.Printf("对话助手出错：%v\n%s", r, debug.Stack())
			reply, err = Reply{}, fmt.Errorf("AI 助手内部异常（%v）", r)
		}
	}()
	return ask(ctx, hist, text, extra, onTool)
}
