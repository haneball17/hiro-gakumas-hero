// Package plugintest 是插件测试用的假宿主。
package plugintest

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// Host 是假的 plugin.Host：工具层按命令前几个词返回预置信封，Go 同步执行，其它动作记下来。
type Host struct {
	mu       sync.Mutex
	Resp     map[string]hiroapi.Result
	Calls    [][]string
	RunArgs_ [][]string
	Asked    []string
	Posted   []plugin.Card
	Panel    [2]string
	Closed   bool
	Jobs     map[string]*plugin.JobView
	Live     string
	Chat     map[string]bool // 在对话里开的局
	Busy_    bool            // 助手正在回复
	Pending_ bool            // 有确认卡在等 / 正在确认
	OnGo     func()          // 每次 Go 之前调（测试里模拟「过了一会儿」状态变了）
	Hold     bool            // Go 的活先排着不跑（测「进行中」的样子），Release 再跑
	held     []func() func()
	HomeDir  string
	At       time.Time
}

// New 建一个假宿主；resp 的键是命令前几个词（"run status"）。
func New(resp map[string]string) *Host {
	h := &Host{Resp: map[string]hiroapi.Result{}, Jobs: map[string]*plugin.JobView{}, At: time.Date(2026, 11, 24, 1, 30, 0, 0, time.Local)}
	for k, v := range resp {
		h.Resp[k] = hiroapi.Result{OK: true, Data: json.RawMessage(v)}
	}
	return h
}

func (h *Host) Call(_ context.Context, args []string) hiroapi.Result {
	h.mu.Lock()
	defer h.mu.Unlock()
	h.Calls = append(h.Calls, append([]string{}, args...))
	for n := len(args); n > 0; n-- {
		if r, ok := h.Resp[strings.Join(args[:n], " ")]; ok {
			return r
		}
	}
	return hiroapi.Result{OK: false, Error: &hiroapi.CliError{Code: "not_found", Message: "假宿主没有 " + strings.Join(args, " ")}}
}

// Called 是有没有调过以 prefix 开头的命令。
func (h *Host) Called(prefix string) bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	for _, c := range h.Calls {
		if strings.HasPrefix(strings.Join(c, " "), prefix) {
			return true
		}
	}
	return false
}

func (h *Host) Go(work func() func()) {
	if h.OnGo != nil {
		h.OnGo()
	}
	if h.Hold {
		h.held = append(h.held, work)
		return
	}
	if apply := work(); apply != nil {
		apply()
	}
}

// Release 跑完 Hold 时排着的活（按顺序），并取消 Hold。
func (h *Host) Release() {
	h.Hold = false
	held := h.held
	h.held = nil
	for _, work := range held {
		if apply := work(); apply != nil {
			apply()
		}
	}
}
func (h *Host) Ask(text string)                    { h.Asked = append(h.Asked, text) }
func (h *Host) Post(text string, card plugin.Card) { h.Posted = append(h.Posted, card) }
func (h *Host) RunArgs(label string, args []string) {
	h.RunArgs_ = append(h.RunArgs_, append([]string{label}, args...))
}
func (h *Host) OpenPanel(id, route string) { h.Panel = [2]string{id, route} }
func (h *Host) ClosePanel()                { h.Closed = true }
func (h *Host) Job(id string) *plugin.JobView {
	v, ok := h.Jobs[id]
	if !ok {
		v = &plugin.JobView{}
		h.Jobs[id] = v
	}
	return v
}
func (h *Host) LiveJob() string { return h.Live }

// Busy 是 Busy_。
func (h *Host) Busy() bool { return h.Busy_ }

// Pending 是 Pending_。
func (h *Host) Pending() bool { return h.Pending_ }

// ChatJob 是 Chat 里记着的局。
func (h *Host) ChatJob(id string) bool { return h.Chat[id] }
func (h *Host) Home() string           { return h.HomeDir }
func (h *Host) Now() time.Time         { return h.At }

var _ plugin.Host = (*Host)(nil)

// Panel 把插件面板包成和宿主里一样的竖排容器（测试用）。
func PanelView(f func(c *ui.Context)) func(c *ui.Context) {
	return func(c *ui.Context) {
		ui.Column(c).Fill().Padding(kit.S4, kit.S5).Gap(kit.S4).Children(func() { f(c) })
	}
}

// PageView 像页面外框那样画一个插件的一页：Panel 在上，ActionBar（有的话）钉在下面。
func PageView(p *plugin.Plugin, h plugin.Host, route string) func(c *ui.Context) {
	return func(c *ui.Context) {
		ui.Column(c).Fill().Children(func() {
			ui.Scroll(c).Grow(1).Padding(kit.S4, kit.S5).Gap(kit.S4).Children(func() { p.Panel(c, h, route) })
			if p.ActionBar != nil {
				ui.Column(c).Shrink(0).Padding(kit.S3, kit.S5).Children(func() { p.ActionBar(c, h, route) })
			}
		})
	}
}

// ClickButton 按读屏看到的按钮名字点（名字和别的文字重了时用，比 Tester.Click 准）。
func ClickButton(tt *ui.Tester, name string) error {
	a, ok := tt.AccessByRole(ui.RoleButton, name)
	if !ok { // kit.Tabs 的分段按钮对读屏软件是「分页」角色，点法一样
		a, ok = tt.AccessByRole(ui.RoleTab, name)
	}
	if !ok {
		return fmt.Errorf("没有叫 %q 的按钮", name)
	}
	b := a.Bounds
	tt.ClickAt(b.X+b.W/2, b.Y+b.H/2)
	return nil
}
