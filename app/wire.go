package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"

	"github.com/egoist/mygo"

	"github.com/matto49/hiro-gakumas-hero/app/extplugin"
	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/cockpit"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/common"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/library"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plan"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/settings"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/start"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/usage"
	"github.com/matto49/hiro-gakumas-hero/app/shell"
)

// appDeps 是搭原生界面要的东西；测试里换掉 Call / Run / Ready。
type appDeps struct {
	PreviewStart shell.StartPreviewer

	Home      string
	Call      hiroapi.Caller
	Hiro      *Hiro
	Assistant *Assistant
	Bootstrap *Bootstrap
	Run       shell.Runner
	// Ready 盖掉 Bootstrap 的「环境装好没」（测试用）；nil 时用 Bootstrap.Status。
	Ready          func(ctx context.Context) bool
	StationProbe   func(context.Context, string) stationStatus
	StationInstall func() (string, string)
	// Web 是侧边面板的网页视图（nil：测试里不接）。
	Web *webPanels
	// Quit 关掉整个程序（「跑完关助手」）；nil：测试里不接，侧栏不出这个开关。
	Quit func()
	// Updater 是界面本身的更新（mygo 自动更新）；nil：测试里不接，设置页只写版本。
	Updater settings.AppUpdater
}

// buildApp 注册内置插件，搭出主界面。
func buildApp(d appDeps) *shell.App {
	reg := &plugin.Registry{}
	// 插件的 requires.hiro 按这个版本比（开发构建为空，一律算满足）；官方插件清单查 main 上的最新版
	mgr := &extplugin.Manager{Home: d.Home, Reg: reg, AppVersion: mygo.App.Version(), OfficialURL: extplugin.OfficialURL}
	cache := &settingsCache{a: d.Assistant}
	common.GridView = func() bool { return cache.Get().LibraryGrid } // 设置「卡片显示：网格」（资料库、偶像卡选择器每帧问）
	var app *shell.App
	sd := settingsDeps(d, cache)
	station := setupStation(d, mgr, cache, &sd)
	sd.OnWizardDone = func() { // R11：第一次用，自己扫一遍从没扫过的库存
		if app != nil {
			app.FirstScan()
		}
	}
	sd.Quit = d.Quit
	set := settings.New(sd)
	reg.Add(start.New())
	reg.Add(plan.New())
	reg.Add(library.New())
	reg.Add(cockpit.New())
	reg.Add(usage.New())
	reg.Add(mgr.TabPlugin())
	reg.Add(set.Plugin())
	mgr.Load() // 同意过的外部插件排在内置插件后面
	plugins = mgr
	if d.Web != nil {
		d.Web.hook(mgr.Dir)
	}
	a := d.Assistant
	a.ExtTools = func() []ExtTool {
		var out []ExtTool
		for _, t := range mgr.AgentTools() {
			spec := ToolSpec{Name: t.Name, ToolName: t.Name, Risk: "read", Help: "（插件「" + t.Plugin + "」）" + t.Tool.Help, Agent: true}
			for _, arg := range t.Tool.Args {
				spec.Args = append(spec.Args, ToolArg{Name: arg.Name, Help: arg.Help, Type: arg.Type, Required: arg.Required, Choices: arg.Choices})
			}
			run := t.Run
			out = append(out, ExtTool{Spec: spec, Run: func(ctx context.Context, args map[string]any) Result { return run(ctx, app, args) }})
		}
		return out
	}
	app = shell.New(shell.Deps{
		PreviewStart: d.PreviewStart,

		Call:    d.Call,
		Threads: &Threads{Home: d.Home},
		Run:     d.Run,
		Home:    d.Home,
		Ask: func(ctx context.Context, history []shell.Turn, text, extra string, onTool func(string, string)) (shell.Reply, error) {
			h := make([]Turn, len(history))
			for i, t := range history {
				h[i] = Turn{Role: t.Role, Content: t.Content}
			}
			r, err := a.AskWith(ctx, h, text, extra, onTool)
			return shell.Reply{Text: r.Text, Cards: jsonCards(r.Cards)}, err
		},
		HasModel:     func() bool { return cache.hasModel() },
		Notice:       runtimeNotice(d.Bootstrap),
		Gate:         set.Gate,
		Permission:   func() string { return cache.Get().Permission },
		MemorySlices: func() bool { return !cache.Get().MemorySlicesOff }, // D10 缺省开
		SetPermission: func(level string) error {
			s := cache.Get()
			s.Permission = level
			if level == shell.PermAll {
				s.AllowAllConfirmed = true
			}
			return cache.Save(s, "")
		},
		AllowAllConfirmed: func() bool { return cache.Get().AllowAllConfirmed },
		AssistantOn:       func() bool { return !cache.Get().AssistantOff }, // 设计 2026-12-04：缺省开
		SetAssistant: func(on bool) error {
			s := cache.Get()
			s.AssistantOff = !on
			return cache.Save(s, "")
		},
		AfterRun: func() string {
			st := cache.Get()
			game, self := st.CloseGameAfter && settings.CloseGameSupported, st.CloseSelfAfter && d.Quit != nil
			switch {
			case game && self:
				return "自动关闭游戏与助手（下次启动需先手动打开游戏）"
			case game:
				return "自动关闭游戏（下次启动需先手动打开游戏）"
			case self:
				return "自动关闭助手"
			}
			return ""
		},
		OpenIn: func() string { return cache.Get().OpenIn },
	}, reg)
	station.restore(app)
	return app
}

// plugins 是外部插件管理（hiroplug:// 协议找插件目录用）。
var plugins *extplugin.Manager

// jsonCards 把 agent 回的卡片（里面有 *Pending、*CliError 这类结构体）变成和存盘一样的 JSON 形状，界面只认这种。
func jsonCards(in []map[string]any) []plugin.Card {
	out := make([]plugin.Card, 0, len(in))
	for _, c := range in {
		var m map[string]any
		convert(c, &m)
		if m != nil {
			out = append(out, m)
		}
	}
	return out
}

// settingsCache 缓存 settings.json（界面每帧都要问）：2 秒内不重读，保存后立刻失效；命令行 agent 找没找到也一起缓存。
type settingsCache struct {
	a    *Assistant
	mu   sync.Mutex
	val  Settings
	at   time.Time
	look map[string]bool
}

const settingsTTL = 2 * time.Second

func (c *settingsCache) Get() Settings {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.at.IsZero() || time.Since(c.at) > settingsTTL {
		c.val, c.at, c.look = c.a.Settings(), time.Now(), nil
	}
	return c.val
}

func (c *settingsCache) Save(s Settings, key string) error {
	err := c.a.Save(s, key)
	c.mu.Lock()
	c.at = time.Time{}
	c.mu.Unlock()
	return err
}

// hasModel 是现在能不能直接和 agent 说话。
func (c *settingsCache) hasModel() bool {
	s := c.Get()
	switch s.Provider {
	case "none":
		return false
	case "codex", "claude":
		c.mu.Lock()
		defer c.mu.Unlock()
		if c.look == nil {
			c.look = map[string]bool{}
		}
		ok, seen := c.look[s.Provider]
		if !seen {
			_, err := exec.LookPath(s.Provider)
			ok = err == nil
			c.look[s.Provider] = ok
		}
		return ok
	}
	return s.HasKey
}

func convert(from, to any) {
	b, _ := json.Marshal(from)
	_ = json.Unmarshal(b, to)
}

func settingsDeps(d appDeps, cache *settingsCache) settings.Deps {
	a, boot := d.Assistant, d.Bootstrap
	return settings.Deps{
		Settings: func() settings.Settings {
			var s settings.Settings
			convert(cache.Get(), &s)
			return s
		},
		Save: func(s settings.Settings, key string) error {
			var m Settings
			convert(s, &m)
			before := cache.Get().uinetResident()
			if err := cache.Save(m, key); err != nil {
				return err
			}
			if now := m.uinetResident(); d.Hiro != nil && now != before {
				go d.Hiro.syncUINet(now)
			}
			return nil
		},
		Providers: func() []settings.Preset {
			out := make([]settings.Preset, len(Presets))
			for i, p := range Presets {
				out[i] = settings.Preset{ID: p.ID, BaseURL: p.BaseURL, DefaultModel: p.DefaultModel, KeyURL: p.KeyURL}
			}
			return out
		},
		Models: a.Models,
		Test: func(ctx context.Context) (bool, string) {
			r := a.Test(ctx)
			return r.OK, r.Message
		},
		BootStatus: func(ctx context.Context) settings.BootStatus {
			st := boot.Status(ctx)
			out := settings.BootStatus{Ready: st.Ready}
			if d.Ready != nil {
				out.Ready = d.Ready(ctx)
			}
			for _, s := range st.Steps {
				out.Steps = append(out.Steps, s.Title)
			}
			if st.Error != nil {
				out.Err = st.Error.Message + "。" + st.Error.Hint
			}
			out.Behind = behindText(boot.Home, boot.env(ctx, false).Version)
			return out
		},
		BootUpgrade: func(ctx context.Context, onLine func(string)) error {
			return boot.Upgrade(ctx, func(p Progress) { onLine(p.Line) })
		},
		BootRun: func(ctx context.Context, onLine func(string)) error {
			return boot.RunLines(ctx, func(p Progress) { onLine(p.Line) })
		},
		BootReset: boot.Reset,
		DataUpdate: func(ctx context.Context, onLine func(string)) hiroapi.Result {
			if d.Hiro == nil {
				return d.Call(ctx, []string{"data", "update"})
			}
			return d.Hiro.Stream(ctx, []string{"data", "update"}, onLine)
		},
		SetSecret: func(ctx context.Context, name, value string) hiroapi.Result {
			if d.Hiro == nil {
				return hiroapi.Result{Error: &hiroapi.CliError{Code: "error", Message: errors.New("运行环境不可用").Error()}}
			}
			return d.Hiro.SetSecret(ctx, name, value)
		},
		RelaunchAdmin:      relaunchAdmin,
		AppUpdate:          d.Updater,
		Runtime:            runtimeInfo(d.Home),
		MarkRuntimeUpgrade: markRuntimeUpgrade(d.Home),
		TakeRuntimeUpgrade: takeRuntimeUpgrade(d.Home),
		PickFolder:         pickFolderFor(d),
		SwitchHome:         switchHomeFor(d),
		DmmComponent:       dmmComponentFunc(d.Home),
	}
}

func (s Settings) uinetResident() bool {
	return s.ExamUINetResident && !s.ExamUINetOff
}

// pickFolderFor / switchHomeFor：没有运行环境（测试里的 appDeps）时为 nil，存储空间页只写数据目录在哪。
func pickFolderFor(d appDeps) func() (string, error) {
	if d.Hiro == nil {
		return nil
	}
	return pickFolder
}

func switchHomeFor(d appDeps) func(dest string) error {
	if d.Hiro == nil {
		return nil
	}
	return func(dest string) error {
		_, err := newHomeSwitcher(d.Home, d.Hiro).Switch(dest)
		return err
	}
}

func isKnownDmmComponentPhase(phase string) bool {
	switch phase {
	case "unmanaged", "staged", "backed_up", "applying", "pending_verify", "committed", "rolling_back", "rolled_back", "blocked_recovery":
		return true
	default:
		return false
	}
}

func isKnownDmmStage(stage string) bool {
	switch stage {
	case "not_installed", "plugin_not_active", "resources_not_ready", "screen_unverified", "ready", "manual_required":
		return true
	default:
		return false
	}
}

func isSafeDmmComponentPhase(phase string) bool {
	return phase == "committed" || phase == "unmanaged" || phase == "rolled_back"
}

func failCloseDmmComponentStatus(st *settings.DmmComponentStatus, msg string) {
	st.OK = false
	st.TasksAllowed = false
	st.RecoveryRequired = true
	if st.RecoveryAction == "" || st.RecoveryAction == "none" {
		st.RecoveryAction = "manual_recovery_required"
	}
	if st.Error == "" && msg != "" {
		st.Error = msg
	}
}

func decodeDmmComponentStatus(out []byte, cmdErr error) (settings.DmmComponentStatus, error) {
	trimmed := bytes.TrimSpace(out)
	var st settings.DmmComponentStatus
	var jErr error
	if len(trimmed) > 0 && trimmed[0] == '{' {
		jErr = json.Unmarshal(trimmed, &st)
	} else {
		jErr = errors.New("output is not a JSON object")
	}
	if jErr == nil {
		var meta struct {
			HasTasksAllowed     *bool `json:"tasks_allowed"`
			HasRecoveryRequired *bool `json:"recovery_required"`
			Ledger              *struct {
				Status        string `json:"status"`
				Phase         string `json:"phase"`
				ManifestID    string `json:"manifest_id"`
				CombinationID string `json:"combination_id"`
			} `json:"ledger,omitempty"`
		}
		metaErr := json.Unmarshal(trimmed, &meta)
		if st.SchemaVersion > 1 || st.SchemaVersion < 0 {
			st.Status = "unknown_schema"
			st.Phase = "unknown_schema"
			failCloseDmmComponentStatus(&st, fmt.Sprintf("unsupported component schema_version: %d", st.SchemaVersion))
			return st, nil
		}
		if metaErr != nil {
			st.Status = "blocked_recovery"
			st.Phase = "blocked_recovery"
			failCloseDmmComponentStatus(&st, fmt.Sprintf("DMM 组件元数据解析失败（%v）", metaErr))
			return st, nil
		}
		rawStatus, rawPhase := st.Status, st.Phase
		if meta.Ledger != nil {
			if st.Status == "" {
				st.Status = meta.Ledger.Status
			}
			if st.Phase == "" {
				st.Phase = meta.Ledger.Phase
			}
			if st.ManifestID == "" {
				st.ManifestID = meta.Ledger.ManifestID
			}
			if st.CombinationID == "" {
				st.CombinationID = meta.Ledger.CombinationID
			}
		}
		if st.Phase == "" {
			st.Phase = st.Status
		}
		if st.Status == "" {
			st.Status = st.Phase
		}
		if st.Status == "" || st.Phase == "" {
			st.Status = "blocked_recovery"
			st.Phase = "blocked_recovery"
			failCloseDmmComponentStatus(&st, "DMM 组件输出缺少状态字段")
		} else if !isKnownDmmComponentPhase(st.Status) || !isKnownDmmComponentPhase(st.Phase) || st.Status != st.Phase {
			failCloseDmmComponentStatus(&st, fmt.Sprintf("DMM 组件状态无效或不一致（status=%q, phase=%q）", st.Status, st.Phase))
		} else {
			safePhase := isSafeDmmComponentPhase(st.Status)
			if safePhase && (rawStatus == "" || rawPhase == "") {
				st.Status = "blocked_recovery"
				st.Phase = "blocked_recovery"
				failCloseDmmComponentStatus(&st, "DMM 组件输出缺少状态字段")
			} else if safePhase && meta.Ledger != nil && ((meta.Ledger.Status != "" && meta.Ledger.Status != st.Status) || (meta.Ledger.Phase != "" && meta.Ledger.Phase != st.Phase)) {
				failCloseDmmComponentStatus(&st, fmt.Sprintf("DMM 组件账本状态不一致（status=%q, ledger_status=%q, ledger_phase=%q）", st.Status, meta.Ledger.Status, meta.Ledger.Phase))
			} else {
				if meta.HasTasksAllowed == nil {
					st.TasksAllowed = safePhase
				}
				if !safePhase {
					st.TasksAllowed = false
					st.RecoveryRequired = true
					if st.Status == "blocked_recovery" {
						failCloseDmmComponentStatus(&st, "")
					}
				} else if meta.HasRecoveryRequired == nil {
					st.RecoveryRequired = !st.TasksAllowed
				}
			}
		}
		if st.RecoveryRequired && st.TasksAllowed {
			failCloseDmmComponentStatus(&st, "DMM 组件要求恢复，任务已阻断")
		}
		if st.PendingInputBlocked {
			failCloseDmmComponentStatus(&st, "DMM 存在未决输入，任务已阻断")
		}
		if st.Stage != "" && !isKnownDmmStage(st.Stage) {
			st.Stage = "manual_required"
			st.StageLabel = "需要人工接管"
			failCloseDmmComponentStatus(&st, "DMM 组件返回未知阶段状态，已阻断")
		}
		if st.StageLabel == "" && st.Stage != "" {
			st.StageLabel = settings.DmmStageLabel(&st)
		}
		if !st.OK {
			st.TasksAllowed = false
			st.RecoveryRequired = true
		}
		if cmdErr != nil {
			failCloseDmmComponentStatus(&st, cmdErr.Error())
		}
		return st, nil
	}
	rawMsg := strings.TrimSpace(string(out))
	if rawMsg == "" && cmdErr != nil {
		rawMsg = cmdErr.Error()
	}
	errMsg := fmt.Sprintf("DMM 组件输出非合法 JSON（%v）", jErr)
	if rawMsg != "" {
		errMsg = fmt.Sprintf("%s: %s", errMsg, rawMsg)
	}
	failSt := settings.DmmComponentStatus{
		OK:               false,
		Status:           "blocked_recovery",
		Phase:            "blocked_recovery",
		TasksAllowed:     false,
		RecoveryRequired: true,
		RecoveryAction:   "manual_recovery_required",
		Error:            errMsg,
		ErrorType:        "InvalidJSONOutput",
	}
	return failSt, errors.New(errMsg)
}

func dmmComponentFunc(home string) func(context.Context, string, string, bool) (settings.DmmComponentStatus, error) {
	if runtime.GOOS != "windows" {
		return nil
	}
	return func(ctx context.Context, action, gameDir string, takeover bool) (settings.DmmComponentStatus, error) {
		py := venvPython(home, runtime.GOOS)
		if _, err := os.Stat(py); err != nil {
			return settings.DmmComponentStatus{}, errors.New("运行环境尚未安装，请先在「运行环境」完成初始化")
		}
		argv := []string{"-m", "hiro.devices.dmm_components", action, "--ledger-dir", filepath.Join(home, "dmm-ledger"), "--json"}
		loc := readDmmLocale(home)
		if loc == "" {
			loc = "ja"
		}
		argv = append(argv, "--locale", loc)
		if dir := strings.TrimSpace(gameDir); dir != "" {
			argv = append(argv, "--game-dir", dir)
		}
		if takeover && action == "install" {
			argv = append(argv, "--takeover-conflicts")
		}
		src := filepath.Join(home, "src")
		cmd := exec.CommandContext(ctx, py, argv...)
		cmd.Dir = src
		cmd.Env = append(os.Environ(), "PYTHONUTF8=1", "HIRO_HOME="+home, "HIRO_DMM_LOCALE="+loc)
		out, err := cmd.CombinedOutput()
		return decodeDmmComponentStatus(out, err)
	}
}
