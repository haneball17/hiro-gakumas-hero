// Package settings 是内置的「设置」插件：模型、游戏账号、环境、插件管理；第一次使用的整窗流程；
// 侧栏底部的游戏连接和模型；游戏连接状态的上下文（设计稿 §8）。
package settings

import (
	"context"
	"errors"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// Settings 和 main 里 Assistant 的 Settings 同形（settings.json）。
type Settings struct {
	StationEnabled *bool  `json:"station_enabled,omitempty"`
	StationSubject string `json:"station_subject,omitempty"`

	Provider   string          `json:"provider"`
	Model      string          `json:"model,omitempty"`
	BaseURL    string          `json:"base_url,omitempty"`
	HasKey     bool            `json:"has_key"`
	HasKeys    map[string]bool `json:"has_keys,omitempty"`
	WizardDone bool            `json:"wizard_done,omitempty"`
	WizardStep int             `json:"wizard_step,omitempty"`
	// Permission 是操作权限档（ask / read / readwrite / all，空 = read）；AllowAllConfirmed 是第一次切到 all 时确认过。
	Permission        string `json:"permission,omitempty"`
	AllowAllConfirmed bool   `json:"allow_all_confirmed,omitempty"`
	// ScanBeforeStart：开局前自动补扫回忆（设计 5.6，缺省关；hiro.memory_refresh 读 settings.json 的 scan_before_start）。
	ScanBeforeStart bool `json:"scan_before_start,omitempty"`
	// MemorySlicesOff：关掉了「回忆按片扫描」（筛选 + 入手排序、增量补扫、一键全收集、首次进入走一键全收集）。
	// D10（用户 11-26 18:14 定）缺省开：没写就是开，玩家关了才记 true。原来的 memory_slices（缺省关时勾上才写）不再读，开着照样是开。
	MemorySlicesOff bool `json:"memory_slices_off,omitempty"`
	// MemoryScanResumeOff：关掉了「回忆扫描从断点接着扫」（#454，12-08 matto 定缺省开；hiro.memory_scan 读 memory_scan_resume_off）。
	MemoryScanResumeOff bool `json:"memory_scan_resume_off,omitempty"`
	// AI 两种模式（设计 2026-12-04）：ProduceAIOff 关掉「育成兜底」（育成里完全不用模型，开局给 HIRO_LLM=off）；
	// AssistantOff 关掉「通用助手」（对话不调模型，任务出错也不自动分析）。缺省都开：没写就是开，玩家关了才记 true。
	ProduceAIOff bool `json:"produce_ai_off,omitempty"`
	AssistantOff bool `json:"assistant_off,omitempty"`
	// ErrorShotsToModelOff：关掉「出错分析附截图」（缺省附：出错画面作为图片交给模型，设计 2026-12-04「看截图」）。
	ErrorShotsToModelOff bool `json:"error_shots_to_model_off,omitempty"`
	// CloseGameAfter：任务正常完成后自动关游戏（出错 / 暂停 / 中断保留现场）（侧栏底部的开关，11-25 用户：要一个所有任务通用、随手开关的）
	CloseGameAfter bool `json:"close_game_after,omitempty"`
	// CloseSelfAfter：任务正常完成后连初星助手自己也关掉（侧栏底部，11-26 用户：这个用得很多）
	CloseSelfAfter bool `json:"close_self_after,omitempty"`
	// OpenIn：打开时进哪种界面："chat" = 问 AI，其余 = 页面（首页，缺省；11-26 用户定）
	OpenIn string `json:"open_in,omitempty"`
	// LibraryGrid：资料库的偶像卡 / 支援卡 / 回忆和开局、编成方案页的偶像卡选择器按网格显示（带搜索、筛选、翻页；缺省列表）。
	// 对话右侧窄面板里的资料库仍是列表（common.GridView 读它）
	LibraryGrid bool `json:"library_grid,omitempty"`
	// 培育（11-27 设置页「培育」一节；hiro.cli.play_prefs 在任务启动时变成环境变量）：
	// Live：play（缺省）/ play_pick / watch / pick / auto；UnreadStory：skip / stop；RetryMax："0"–"3"（空 = 3）。
	// 每场考试快速 / 搜索在开局页按场次选（start-prefs.json），不在这里
	// 三个开关不带 omitempty：不勾也写 false，盖过启动环境里的同名变量（界面上看到的就是实际生效的）
	Live              string `json:"live,omitempty"`
	UnreadStory       string `json:"unread_story,omitempty"`
	RetryMax          string `json:"retry_max,omitempty"`
	UserWait          string `json:"user_wait,omitempty"` // 所有「等你」的秒数："30" / "60"（空 = 60）/ "120" / "180" / "300"（hiro.cli.play_prefs）
	RetryHandoff      bool   `json:"retry_handoff"`
	HifGuides         bool   `json:"hif_guides"`
	ExamScheduleProbe bool   `json:"exam_schedule_probe"`
	ExamUINetOff      bool   `json:"exam_uinet_off,omitempty"`
	ExamUINetResident bool   `json:"exam_uinet_resident,omitempty"`
	// ExamEngineGakumas：使用独立考试引擎（gakumas-engine，可选的实验功能，12-03 用户定缺省关；hiro.cli.play_prefs 变成 HIRO_GAKUMAS_ENGINE）。
	// ExamEngineSeedlock：它的子开关「种子还原」（反推随机种子、提前知道抽牌，缺省关；用了的对局单独标记、不算进正常战绩；只在上一项开着时生效）。
	ExamEngineGakumas  bool `json:"exam_engine_gakumas,omitempty"`
	ExamEngineSeedlock bool `json:"exam_engine_seedlock,omitempty"`
	// GkmsOff：关掉随包的 GKMS 育成插件（12-07 用户定：装了 GKMS 就默认启用、插件市场里是「内置」卡；
	// hiro.cli.play_prefs 变成 HIRO_GKMS=0）。没装 GKMS 时开不开都一样。
	GkmsOff bool `json:"gkms_off,omitempty"`
	// FormationAnySlot：关掉了「开局用固定编成位 18–20」（11-29 用户定：缺省开，开局要写编成时写进 18–20 号、允许覆盖、不再确认；
	// hiro.brain.formation_plan.reserved_on 读）。关掉后回到挑空位、都满了停下问。
	FormationAnySlot bool `json:"formation_any_slot,omitempty"`
	// CardSearchFilterIdol / CardSearchFilterSupport：编成找卡前先用游戏内筛选（选偶像按头像、找自有支援卡按类型；缺省都关，还没实机验证；
	// hiro.cli.play_prefs 变成 HIRO_CARD_SEARCH_FILTER）
	CardSearchFilterIdol    bool `json:"card_search_filter_idol,omitempty"`
	CardSearchFilterSupport bool `json:"card_search_filter_support,omitempty"`
	// 存储空间（11-28 设置「存储空间」页；hiro.cli.storage 读）：Shots / DailyShots：""（= off，缺省不保存）/ 7d / all；
	// ErrorShotsOff：截图不保存时出错也不留画面；LogDays：""（= 30）/ 7 / 0（不删）；StorageCap（自动清理上限）：""（= 2 GB）/ 1 / 5 / 10 / 20 / 0（不自动清理）
	Shots         string `json:"shots,omitempty"`
	DailyShots    string `json:"daily_shots,omitempty"`
	ErrorShotsOff bool   `json:"error_shots_off,omitempty"`
	LogDays       string `json:"log_days,omitempty"`
	StorageCap    string `json:"storage_cap,omitempty"`
	// BetaUpdates：「检查更新」也看测试版（rc，GitHub 上的预发布）；缺省只收正式版（update.go）
	BetaUpdates bool `json:"beta_updates,omitempty"`
	// DmmGameDir：Windows DMM 版游戏安装目录。
	DmmGameDir string `json:"dmm_game_dir,omitempty"`
	// DmmLocale：DMM 游戏界面语言模式（"" / "ja" 缺省 = 日文原版；"zh-CN" = 已核定的 Hosted GakuLocalify 简体中文组合）。
	DmmLocale string `json:"dmm_locale,omitempty"`
}

// NormalizeDmmLocale 校验并归一化 DMM 语言模式（"" / "ja" → "ja"，"zh-CN" → "zh-CN"），其余值报错。
func NormalizeDmmLocale(raw string) (string, error) {
	v := strings.TrimSpace(raw)
	switch v {
	case "", "ja":
		return "ja", nil
	case "zh-CN":
		return "zh-CN", nil
	default:
		return "", errors.New("不支持的 DMM 语言模式：" + v + "（仅支持 ja 或 zh-CN）")
	}
}

// permLevels 是「操作权限」的四档（11-25 review，参考 dsh）。
var permLevels = []struct{ id, name, desc string }{
	{"ask", "每次确认", "所有游戏操作均弹出确认。"},
	{"read", "低风险自动", "扫描、检查、日常与空编成位自动执行；开局与覆盖已有编成需确认。"},
	{"readwrite", "仅开局确认", "仅培育开局、续打与初星课题需确认，其余自动执行。"},
	{"all", "全自动", "开局也直接执行；花钻石与放弃培育始终禁止。"},
}

// Preset 是一家 API 服务商。
type Preset struct {
	ID           string
	BaseURL      string
	DefaultModel string
	KeyURL       string
}

// BootStatus 是运行环境装没装好。
type BootStatus struct {
	Ready bool
	Steps []string
	Err   string
	// Behind：程序（HIRO_HOME/src）和界面不是一个版本时的白话说明（G5）；一致时为空。
	Behind string
}

// Deps 是设置插件要的宿主能力（main 里接 Assistant / Bootstrap / Hiro.SetSecret）。
type Deps struct {
	StationPanel func(c *ui.Context, h plugin.Host)

	Settings   func() Settings
	Save       func(s Settings, key string) error
	Providers  func() []Preset
	Models     func(ctx context.Context, provider, baseURL, key string) ([]string, error)
	Test       func(ctx context.Context) (bool, string)
	BootStatus func(ctx context.Context) BootStatus
	BootRun    func(ctx context.Context, onLine func(string)) error
	BootReset  func() error
	// BootUpgrade 把程序换成和界面同版本的（「更新运行环境」，G5）；nil 时不显示按钮。
	BootUpgrade func(ctx context.Context, onLine func(string)) error
	// DataUpdate 跑 hiro data update，每行进度交给 onLine，返回最后的信封（游戏数据更新，P2）；nil 时用 Host.Call（没有进度）。
	DataUpdate func(ctx context.Context, onLine func(string)) hiroapi.Result
	SetSecret  func(ctx context.Context, name, value string) hiroapi.Result
	// OnModelChanged 在模型设置保存后调用（shell 重新决定能不能直接说话）。
	OnModelChanged func()
	// OnWizardDone 在第一次使用的向导走完时调用（shell 自己扫一遍从没扫过的库存，R11）。
	OnWizardDone func()
	// RelaunchAdmin 以管理员身份重新打开初星助手（Windows：DMM 游戏是管理员运行时普通权限截不到画面，G3）；
	// 先关后台服务再提权重开、关掉当前窗口。nil 表示这个系统不需要（Mac）。
	RelaunchAdmin func() error
	// Quit 关掉初星助手（「跑完关助手」用；关窗口时后台服务一起关）。nil = 不能关。
	Quit func()
	// AppUpdate 是界面本身的更新（mygo 签名自动更新，update.go）；nil 时设置页只写版本。
	AppUpdate AppUpdater
	// Runtime 读 Python 程序是哪来的（HIRO_HOME/src/.hiro-source.json）；nil 时不写「程序」版本。
	Runtime func() RuntimeInfo
	// MarkRuntimeUpgrade 在界面自己更新、重启之前记一笔；TakeRuntimeUpgrade 在下次打开时取走（有就返回 true），
	// 取到了且运行环境和界面不一致，就自动「更新运行环境」。
	MarkRuntimeUpgrade func()
	TakeRuntimeUpgrade func() bool
	// PickFolder 弹选文件夹的系统对话框（后台线程调）；取消返回 ""。SwitchHome 把数据目录改成 dest（只改路径、不复制，
	// 12-08 用户定）、成功后重启初星助手（不返回），失败返回原因、什么都没改（设计 2026-12-07 2.2）。
	// 任一为 nil 时存储空间页只写数据目录在哪。
	PickFolder func() (string, error)
	SwitchHome func(dest string) error

	// DmmComponent 在 Windows 上调用 hiro.devices.dmm_components（status / preflight / verify / recover / rollback）。
	DmmComponent func(ctx context.Context, action, gameDir string, takeover bool) (DmmComponentStatus, error)
}

// DmmComponentStatus 是 DMM 组件事务管理 CLI 的版本化返回摘要。
type DmmComponentStatus struct {
	SchemaVersion       int      `json:"schema_version,omitempty"`
	OK                  bool     `json:"ok"`
	Action              string   `json:"action"`
	GameDir             string   `json:"game_dir,omitempty"`
	Status              string   `json:"status,omitempty"`
	Phase               string   `json:"phase,omitempty"`
	ManifestID          string   `json:"manifest_id,omitempty"`
	CombinationID       string   `json:"combination_id,omitempty"`
	ActiveCombinationID string   `json:"active_combination_id,omitempty"`
	TasksAllowed        bool     `json:"tasks_allowed,omitempty"`
	RecoveryRequired    bool     `json:"recovery_required,omitempty"`
	RecoveryAction      string   `json:"recovery_action,omitempty"`
	Conflicts           []string `json:"conflicts,omitempty"`
	NonJpConflicts      []string `json:"non_jp_conflicts,omitempty"`
	ModifiedPaths       []string `json:"modified_paths,omitempty"`
	MissingCapabilities []string `json:"missing_capabilities,omitempty"`
	PendingInputBlocked bool     `json:"pending_input_blocked,omitempty"`
	IdempotentNoOp      bool     `json:"idempotent_noop,omitempty"`
	Locale              string   `json:"locale,omitempty"`
	Stage               string   `json:"stage,omitempty"`
	StageLabel          string   `json:"stage_label,omitempty"`
	MigrationState      string   `json:"migration_state,omitempty"`
	BlockReason         string   `json:"block_reason,omitempty"`
	BackupPath          string   `json:"backup_path,omitempty"`
	VersionChanges      []string `json:"version_changes,omitempty"`
	Error               string   `json:"error,omitempty"`
	ErrorType           string   `json:"error_type,omitempty"`
}

var dmmStageLabels = map[string]string{
	"not_installed":       "未安装",
	"plugin_not_active":   "插件未激活",
	"resources_not_ready": "翻译资源未就绪",
	"screen_unverified":   "画面未核对",
	"ready":               "可以运行",
	"manual_required":     "需要人工接管",
}

// DmmStageLabel 将组件诊断状态映射为 H5 统一中文标签；未知状态一律按「需要人工接管」处理。
func DmmStageLabel(st *DmmComponentStatus) string {
	if st == nil {
		return "画面未核对"
	}
	if st.Stage != "" {
		if label, ok := dmmStageLabels[st.Stage]; ok {
			return label
		}
		return "需要人工接管"
	}
	if st.PendingInputBlocked || st.RecoveryRequired || len(st.NonJpConflicts) > 0 || len(st.ModifiedPaths) > 0 {
		return "需要人工接管"
	}
	switch st.Status {
	case "committed":
		if st.Locale == "zh-CN" {
			return "画面未核对"
		}
		return "可以运行"
	case "pending_verify":
		return "画面未核对"
	case "unmanaged":
		if st.Locale == "zh-CN" {
			return "未安装"
		}
		return "可以运行"
	case "rolled_back":
		if st.Locale == "zh-CN" {
			return "画面未核对"
		}
		return "可以运行"
	case "staged", "backed_up", "applying", "rolling_back", "blocked_recovery", "unknown_schema":
		return "需要人工接管"
	default:
		return "需要人工接管"
	}
}

var providerName = map[string]string{
	"deepseek": "DeepSeek", "kimi": "Kimi", "qwen": "通义千问", "glm": "智谱 GLM", "openai": "OpenAI", "openrouter": "OpenRouter",
	"custom": "自定义（OpenAI 兼容）", "codex": "Codex CLI", "claude": "Claude CLI", "none": "不使用模型",
}

// ProviderLabel 是服务商的中文名。
func ProviderLabel(id string) string {
	if n, ok := providerName[id]; ok {
		return n
	}
	return id
}

// S 是设置插件的状态。
type S struct {
	d Deps

	boot      *BootStatus
	bootKnown bool // 环境状态读回来过（之前什么都不画，免得启动时闪一下「第一次使用」）
	bootLines []string
	booting   bool
	step      int
	sound     bool
	// N27（G3 第 2 轮）：这次刚装好环境就自己进「连接游戏」；「连接游戏」有设备选择，不再连上就自动跳走
	installedNow bool
	modelOK      bool
	reinstallAsk bool   // 点了「重装运行环境」、在等确认
	copiedURL    string // 刚点「复制」复制过的获取地址（按钮写「已复制」）
	modelOKFor   string // 测通的是哪一份表单（formKey）：测通后又改了表单，就不算测通（#267 复审）
	// axAskedAt 是点「打开系统设置」（申请辅助功能权限）的时间，之后一段时间内自动重测（N101）
	axAskedAt time.Time
	axSince   time.Time // 第一次发现缺辅助功能权限的时间：向导里的自动重测从这时起最多等 accessibilityWait
	axRecheck bool      // 已排了一次缺权限的重测（不叠）
	// relaunchErr 是「以管理员身份重新打开」没成的原因（取消了「是否允许」等）
	relaunchErr string
	// stepLoaded / savedStep：向导步数从设置里读过一次；上次存下的步数（变了才存）
	stepLoaded bool
	savedStep  int

	// 模型表单
	formFor  string // 表单是按哪次读到的设置填的
	provider string
	model    string
	baseURL  string
	key      string
	models   []string
	note     string
	noteBad  bool
	busy     bool

	// 账号密码
	secretVals map[string]string
	secretSet  map[string]bool
	secretNote string

	// 游戏连接（Context 在后台线程读，改和读都要拿 devMu）
	devices  devicePicker
	devMu    sync.Mutex
	device   string
	deviceOK *bool
	probedAt time.Time
	// lastProbeOK / lastProbeAt 只记真正试连的结果和时间（侧栏在跑时写「上次检测」用）；关游戏等改的是当前连接状态，不动这两个（#276 CodeRabbit）
	lastProbeOK *bool
	lastProbeAt time.Time
	probing     bool
	doctor      map[string]doctorItem

	// 设置页标签（0 常规与培育 / 1 AI 模型 / 2 游戏与账号 / 3 运行环境）
	tab       int
	lastRoute string
	storage   storageState // 「存储空间」页

	// 程序更新（update.go）
	upd    updState
	opened time.Time
	// 游戏数据（data.go）
	data dataState

	// Windows DMM 组件配置与事务状态
	dmmDirLoaded bool
	dmmDir       string
	dmmStatus    *DmmComponentStatus
	dmmBusy      bool
	dmmNote      string
	dmmNoteBad   bool
	dmmTakeover  bool
}

type doctorItem struct {
	ID        string `json:"id"`
	Title     string `json:"title"`
	OK        *bool  `json:"ok"`
	Detail    string `json:"detail"`
	Next      string `json:"next"`
	NeedAdmin bool   `json:"need_admin"` // 游戏比初星助手权限高（Windows DMM 版），要以管理员身份重新打开
	// NeedAccessibility：Mac 上初星助手没有「辅助功能」权限（横屏 LIVE 要用它让游戏窗口进全屏，N101）
	NeedAccessibility bool `json:"need_accessibility"`
}

// New 建设置插件。
func New(d Deps) *S {
	return &S{d: d, secretVals: map[string]string{}, secretSet: map[string]bool{}}
}

// Plugin 是给注册表的插件。
func (s *S) Plugin() *plugin.Plugin {
	return &plugin.Plugin{
		ID:   "settings",
		Name: "设置",
		Icon: kit.IcSliders,
		Nav: []plugin.NavItem{
			{Label: "存储空间", Icon: kit.IcDisk, Route: "storage"},
			{Label: "设置", Icon: kit.IcSliders, Route: ""},
		},
		Tools:  []string{"doctor"},
		Panel:  func(c *ui.Context, h plugin.Host, route string) { s.panel(c, h, route) },
		Footer: func(c *ui.Context, h plugin.Host) { s.footer(c, h) },
		Checks: func(h plugin.Host) []plugin.Check { return s.checks(h) },
		OnJobEnd: func(h plugin.Host, id string, v *plugin.JobView) {
			s.closeGameAfter(h, v)
			s.reprobeAfterJob(h, v)
		},
		ContextTitle: "游戏",
		Context:      func(context.Context, plugin.Host) string { return s.deviceContext() },
	}
}

// ---- 游戏连接 ----

// Probe 试连一次游戏（doctor --probe，只读截一张图）；有任务在跑时不试（不和任务抢游戏）。
func (s *S) Probe(h plugin.Host) {
	if s.probing || h.LiveJob() != "" {
		return
	}
	s.probing = true
	s.devMu.Lock()
	s.device = "正在检测游戏连接…"
	s.devMu.Unlock()
	h.Go(func() func() {
		var d struct {
			Items []doctorItem `json:"items"`
		}
		err := h.Call(context.Background(), []string{"doctor", "--probe"}).Decode(&d)
		return func() {
			s.devMu.Lock()
			defer s.devMu.Unlock()
			s.probing = false
			s.probedAt = h.Now()
			s.lastProbeAt = s.probedAt
			ok := false
			s.device = "未连接游戏（点击重试）"
			if err != nil {
				s.deviceOK, s.lastProbeOK = &ok, &ok
				// 这次没读到诊断：上次的 platform（比如「已连接、差辅助功能」）不能沿用，deviceContext / 首页按本次结果写（CodeRabbit #435）
				delete(s.doctor, "platform")
				return
			}
			s.doctor = map[string]doctorItem{}
			for _, it := range d.Items {
				s.doctor[it.ID] = it
				if it.ID == "platform" && it.OK != nil && *it.OK {
					ok = true
					label, _, _ := strings.Cut(it.Detail, "：")
					s.device = label + " 已连接"
				}
			}
			it, has := s.doctor["platform"]
			need := has && it.NeedAccessibility
			if !ok && need {
				// N265（12-07 Mac）：游戏连得上、只差「辅助功能」权限。原来照样写「未连接游戏（点击重试）」，AI 据此不肯续跑、
				// 说要先连上游戏；侧栏底部也是这句。deviceOK 仍是 false：向导、首页、确认卡照旧提醒去开权限（N101 / N259）
				label, _, _ := strings.Cut(it.Detail, "：")
				s.device = label + " 已连接（差辅助功能权限）"
			}
			s.deviceOK, s.lastProbeOK = &ok, &ok
			if !need {
				s.axSince = time.Time{}
			} else if s.axSince.IsZero() {
				s.axSince = h.Now()
			}
			// 自动重测有上限（CodeRabbit #244：原来没上限，一直每 3 秒起进程连游戏）：从发现缺权限或点「打开系统设置」起，
			// accessibilityWait 内每 accessibilityRecheck 一次；向导停在「连接游戏」时之后放慢到 accessibilityRecheckSlow，
			// 到 accessibilityWaitSlow 为止（N127：原来 2 分钟就停，用户晚开权限向导就不动了，要点「检测连接」）
			start := s.axSince
			if s.axAskedAt.After(start) {
				start = s.axAskedAt
			}
			waited := h.Now().Sub(start)
			inWizard := s.step == 1 && !s.d.Settings().WizardDone
			asked := !s.axAskedAt.IsZero() && h.Now().Sub(s.axAskedAt) < accessibilityWait
			fast := asked || (inWizard && waited < accessibilityWait)
			slow := inWizard && waited < accessibilityWaitSlow
			if need && (fast || slow) && !s.axRecheck {
				// N101：等用户在系统设置里打开「辅助功能」，开好后自动连上（不用再点「检测连接」）。
				// axRecheck：已经排了一次就不再排（手动「检测连接」等别的入口不会叠出第二条重测链）
				s.axRecheck = true
				delay := accessibilityRecheck
				if !fast {
					delay = accessibilityRecheckSlow
				}
				scheduleRecheck(h, delay, func() {
					s.axRecheck = false
					s.Probe(h)
				})
			}
		}
	})
}

// accessibilityRecheck 是缺「辅助功能」权限时隔多久再试连一次（N101，测试里调短）。只在向导「连接游戏」这一步，
// 或点了「打开系统设置」后 accessibilityWait 之内重测（不在别的页面一直连游戏截图）；向导里之后放慢，见 accessibilityRecheckSlow。
var accessibilityRecheck = 3 * time.Second

// accessibilityRecheckSlow 是向导里过了 accessibilityWait 还没开权限时的重测间隔（N127），到 accessibilityWaitSlow 为止。
var accessibilityRecheckSlow = 15 * time.Second

const (
	accessibilityWait     = 2 * time.Minute
	accessibilityWaitSlow = 20 * time.Minute
)

// scheduleRecheck 隔 delay 后在界面线程跑 f（测试里换掉：假宿主的 Go 是同步的，会一直递归试连）。
var scheduleRecheck = func(h plugin.Host, delay time.Duration, f func()) {
	h.Go(func() func() {
		time.Sleep(delay)
		return f
	})
}

func (s *S) deviceContext() string {
	s.devMu.Lock()
	defer s.devMu.Unlock()
	if s.deviceOK == nil {
		return "还没试连过游戏。"
	}
	when := "（" + s.probedAt.Format("01-02 15:04") + " 试连）"
	if it := s.doctor["platform"]; !*s.deviceOK && it.NeedAccessibility {
		// N265：给 AI 说清楚「连得上」，别当成没连上而不开任务 / 不续跑
		return s.device + when + "：游戏连得上，开局、续跑、扫描都能正常操作游戏；只有横屏 LIVE 黑屏时要让游戏窗口进全屏才用这个权限，" +
			"没有时会在 LIVE 停下等人（开好权限后续跑即可）。权限要玩家自己在系统设置 → 隐私与安全性 → 辅助功能里打开。"
	}
	return s.device + when
}

func (s *S) footer(c *ui.Context, h plugin.Host) {
	s.updateFooter(c, h)
	if s.deviceOK == nil && !s.probing && s.probedAt.IsZero() && h.LiveJob() == "" {
		s.Probe(h)
	}
	s.dataFooter(c, h)
	dot, text := kit.Ink3, s.device
	switch {
	case h.LiveJob() != "":
		dot, text = kit.Brand, "任务进行中"
	case s.deviceOK != nil && *s.deviceOK:
		dot = kit.Good
	case s.deviceOK != nil:
		dot = kit.Bad
	case text == "":
		text = "未检测连接（点击检测）"
	}
	if kit.RowButton(c, "device", text, false).Padding(kit.S0, 0).Children(func() {
		ui.Box(c).Size(7, 7).Radius(4).Background(dot)
		ui.Text(c, text).FontSize(kit.FNote).TextColor(kit.Ink2).MaxLines(1).Ellipsis("…")
	}).Clicked() {
		s.Probe(h)
	}
	// 在跑时不重测连接（会抢游戏）：上次检测的结果另起一行小字、写明是几点测的（11-30 critique P1-1；#276 审查：拼在一行里会被截掉、也可能是旧结果）
	if h.LiveJob() != "" && s.lastProbeOK != nil && !s.lastProbeAt.IsZero() {
		last := "没连上"
		if *s.lastProbeOK {
			last = "已连接"
		}
		ui.Text(c, "上次检测："+last+" "+s.lastProbeAt.Format("15:04")).FontSize(kit.FTag).TextColor(kit.Ink3).Padding(0, 0, 0, kit.S4).MaxLines(1).Ellipsis("…")
	}
	st := s.d.Settings()
	// 「跑完关游戏」「跑完关助手」：常开常关，放在侧栏底部随手点（不进设置页）。
	// 关游戏只有 Windows 能做（DMM / MuMu / 雷电，#123 review：Mac 上每次都报错）
	closeOn, selfOn := st.CloseGameAfter, st.CloseSelfAfter
	if CloseGameSupported {
		ui.Row(c).Key("close-game-after").Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S0, 0).Children(func() {
			ui.Switch(c, &closeOn)
			ui.Text(c, "跑完关游戏").FontSize(kit.FNote).TextColor(kit.Ink2)
		}).Tooltip("任务正常完成后自动关闭游戏；出错、暂停、停止或中断时保留现场")
	}
	if s.d.Quit != nil {
		ui.Row(c).Key("close-self-after").Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S0, 0).Children(func() {
			ui.Switch(c, &selfOn)
			ui.Text(c, "跑完关助手").FontSize(kit.FNote).TextColor(kit.Ink2)
		}).Tooltip("任务正常完成后自动关闭助手（出错、暂停或停止时不关闭）")
	}
	if closeOn != st.CloseGameAfter || selfOn != st.CloseSelfAfter {
		st.CloseGameAfter, st.CloseSelfAfter = closeOn, selfOn
		_ = s.d.Save(st, "")
		st = s.d.Settings()
	}
	label := ProviderLabel(st.Provider)
	if st.Model != "" && needsKey(st.Provider) { // 只有 API 类有模型名
		label += " · " + st.Model
	}
	if needsKey(st.Provider) && !st.HasKey {
		// G3（11-26）：向导里跳过了 Key，这里还显示「DeepSeek · deepseek-flash」，看着像配好了
		label = "未配置模型（点击设置）"
	}
	if kit.RowButton(c, "model", label, false).Padding(kit.S0, 0).Children(func() {
		ui.Icon(c, kit.IcSparkles).FontSize(kit.IconS).TextColor(kit.Ink3)
		ui.Text(c, label).FontSize(kit.FNote).TextColor(kit.Ink2).MaxLines(1).Ellipsis("…")
	}).Clicked() {
		h.OpenPanel("settings", "model")
	}
}

// deviceConnected 是试连过且连上了。
func (s *S) deviceConnected() bool {
	s.devMu.Lock()
	defer s.devMu.Unlock()
	return s.deviceOK != nil && *s.deviceOK
}

// gameHint 是没连上游戏时让玩家照着做的一句（按平台写，不写两套）。
func gameHint() string {
	if runtime.GOOS == "windows" {
		return "打开学マス（DMM 版或模拟器）并停在首页，窗口不要最小化"
	}
	return "打开学マス并停在首页；PlayCover 里要打开 maaTools 开关"
}

// checks 是首页的两项准备状态：游戏连接（读侧栏底部同一份检测结果）、AI 模型。
func (s *S) checks(h plugin.Host) []plugin.Check {
	s.devMu.Lock()
	text, ok, probing := s.device, s.deviceOK, s.probing
	plat := s.doctor["platform"]
	s.devMu.Unlock()
	game := plugin.Check{Name: "游戏", Value: text, Fix: "检测连接", Run: func(h plugin.Host) { s.Probe(h) }}
	switch {
	case h.LiveJob() != "": // 任务在跑时不检测（会抢游戏）：连过就照写，没连过只说在跑
		game.OK = true
		if ok == nil || !*ok {
			game.Value = "任务进行中，暂不检测"
		}
	case ok != nil && *ok:
		game.OK = true
	case ok == nil: // 还没有结果（刚打开）：不算没连上，首页不进「第一次用」，也不给下一步
		game.Value, game.Fix, game.Busy = "正在检测游戏连接…", "", probing
	case probing: // 没连上之后又点了检测：照旧算没连上，按钮写「检测中…」
		game.Value, game.Busy = "正在检测游戏连接…", true
	case plat.NeedAccessibility || plat.NeedAdmin:
		// N259（12-07 Mac）：游戏其实连上了，差的是权限（Mac 辅助功能 / Windows 管理员）。原来照样写「打开学マス并停在首页；
		// PlayCover 里要打开 maaTools 开关」，首页、对话顶上、确认卡都看不出真正原因，只有「设置 → 游戏与账号」里写了。
		game.Value = plat.Detail
		game.Fix, game.Run = "去设置", func(h plugin.Host) {
			s.lastRoute = "" // 上次也从 game 进、之后切了别的标签时，设置页只在 route 变了才切标签：清掉让它重新选（CodeRabbit #426）
			h.OpenPanel("settings", "game")
		}
	default:
		game.Value = gameHint()
		if !s.probedAt.IsZero() {
			game.Value = "刚检测过，还是没连上：" + game.Value
		}
	}
	st := s.d.Settings()
	label := ProviderLabel(st.Provider)
	if st.Model != "" && needsKey(st.Provider) { // 只有 API 类有模型名
		label += " · " + st.Model
	}
	model := plugin.Check{Name: "AI 模型", Value: label, OK: true, Option: true}
	if needsKey(st.Provider) && !st.HasKey {
		model = plugin.Check{Name: "AI 模型", Value: "还没填 Key：认不出的画面交给 AI 处理；不填也能按规则打", Option: true, Fix: "去填 Key",
			Run: func(h plugin.Host) { h.OpenPanel("settings", "model") }}
	}
	return []plugin.Check{game, model}
}

// reprobeAfterJob：N234（12-06 Mac）任务开始前试连失败过（比如那时游戏被命令行任务占着），之后任务都正常连上了游戏，
// 首页和对话顶上却一直挂着「刚检测过，还是没连上：…PlayCover 里要打开 maaTools 开关」——没有任何地方会再试连。
// 任务结束（完成 / 出错）时状态还是「没连上」就隔 closeWait 再试连一次（那时「全部开始」的下一项已经开了就不试，Probe 自己会跳过）。
// 「跑完关游戏」开着时不试：closeGameAfter 会把状态改成「游戏已关闭」。
func (s *S) reprobeAfterJob(h plugin.Host, v *plugin.JobView) {
	if v == nil || (v.State != "done" && v.State != "failed") {
		return
	}
	if st := s.d.Settings(); st.CloseGameAfter && CloseGameSupported {
		return
	}
	stale := func() bool {
		s.devMu.Lock()
		defer s.devMu.Unlock()
		return s.deviceOK != nil && !*s.deviceOK
	}
	if !stale() {
		return
	}
	h.Go(func() func() {
		time.Sleep(closeWait)
		return func() {
			if stale() {
				s.Probe(h)
			}
		}
	})
}

// CloseGameSupported 是这个平台能不能自动关游戏（game close 只支持 Windows 上的 DMM / MuMu / 雷电；测试里可改）。
var CloseGameSupported = runtime.GOOS == "windows"

// closeWait 是任务结束后等多久再关（「全部开始」的下一项这时已经开始了就不关）；测试里调成 0。
var closeWait = 5 * time.Second

// closeRetries 是助手忙 / 有确认卡在等时最多再看几次（每次隔 closeWait，约 2 分钟）。
var closeRetries = 24

// closeGameAfter：「跑完关游戏」开着时，仅在任务正常完成（done）后关游戏；
// 出错、暂停、手动停止或进程中断均保留现场，不关游戏也不关助手。
// 等 5 秒再看：「全部开始」排着的下一项这时已经开始了，就不关（不然下一项连不上游戏）。
// 「跑完关助手」也在这里：游戏要关的先关游戏，关成了再关助手（没关成留着窗口，让你看到原因）。
// chainsToMain：H.I.F 选拔任务勾了「打完选拔接着打本战」：服务接着开本战任务，这时不关游戏（等本战任务结束再关；
// 选拔没过时本战任务也会正常结束）。Go 端要等轮询才看到新任务，靠 LiveJob 判断会在本战开局时把游戏关掉（审查 12-17）。
func chainsToMain(j *plugin.Job) bool {
	mode, _ := j.Params["mode"].(string)
	return j.Kind == "hif" && j.Params["then_main"] == true && (mode == "" || mode == "qualify")
}

func (s *S) closeGameAfter(h plugin.Host, v *plugin.JobView) {
	want := func() (game, self bool) {
		st := s.d.Settings()
		return st.CloseGameAfter && CloseGameSupported, st.CloseSelfAfter && s.d.Quit != nil
	}
	if g, me := want(); v == nil || v.State != "done" || (!g && !me) {
		return
	}
	if v.Job != nil && (v.Job.Kind == "fit-window" || chainsToMain(v.Job)) {
		return
	}
	previewManual := func() bool {
		var preview struct {
			Manual bool `json:"manual"`
		}
		r := h.Call(context.Background(), []string{"game", "preview"})
		return r.Decode(&preview) == nil && preview.Manual
	}
	var check func(left int)
	check = func(left int) {
		h.Go(func() func() {
			time.Sleep(closeWait)
			manual := previewManual()
			return func() {
				// 下一项已经开始：不关
				game, self := want()
				if h.LiveJob() != "" || (!game && !self) {
					return
				}
				// 助手还在回复 / 有确认卡在等你点 / 刚点了「开始」任务还没起来（可能马上接着开下一个任务）：过一会儿再看，
				// 不直接放弃（CodeRabbit #197：原来这里 return，之后再没人检查，开关开着却不关）；也不在确认中途关（#138 review）
				if h.Busy() || h.Pending() {
					if left > 0 {
						check(left - 1)
					} else {
						h.Post("已跳过「跑完关游戏 / 关助手」：助手繁忙或存在待确认操作。", nil)
					}
					return
				}
				if manual {
					h.Post("已跳过「跑完关游戏 / 关助手」：正在手动接管游戏。", nil)
					return
				}
				quit := func() {
					_, self := want()
					if !self {
						return
					}
					// 关游戏那段时间里又开了任务 / 弹了确认卡 / 助手在回复：不关助手（CodeRabbit #138）
					if h.LiveJob() != "" || h.Busy() || h.Pending() {
						h.Post("已跳过「跑完关助手」：当前有新任务或待确认操作。", nil)
						return
					}
					s.d.Quit()
				}
				if !game {
					quit()
					return
				}
				h.Go(func() func() {
					r := h.Call(context.Background(), []string{"game", "close"})
					var d struct {
						Closed bool `json:"closed"`
					}
					ok := r.OK && r.Decode(&d) == nil && d.Closed
					_, self := want()
					manual := ok && self && previewManual()
					return func() {
						if !ok {
							why := "关闭游戏失败（DMM 版需以管理员权限运行助手）"
							if r.Error != nil && r.Error.Message != "" {
								why = r.Error.Message
							}
							h.Post("自动关闭游戏失败："+why, nil)
							return
						}
						// 侧栏的连接状态跟着变（CodeRabbit #123：原来还显示「已连上」）；下一次发起前要先开游戏（#123 review）
						s.devMu.Lock()
						off := false
						s.device, s.deviceOK, s.probedAt = "游戏已关闭（点击重连）", &off, h.Now()
						s.devMu.Unlock()
						h.Post("已按设置自动关闭游戏。下次启动前请先手动打开游戏。", nil)
						if manual {
							h.Post("已跳过「跑完关助手」：正在手动接管游戏。", nil)
							return
						}
						quit()
					}
				})
			}
		})
	}
	check(closeRetries)
}

// ---- 第一次使用 ----

// Recheck 重新读环境状态（装完、走完之后）。
func (s *S) Recheck(h plugin.Host) {
	h.Go(func() func() {
		st := s.d.BootStatus(context.Background())
		return func() {
			s.boot, s.bootKnown = &st, true
			s.resumeRuntimeUpgrade(h) // 界面刚自己更新过：接着把运行环境换成同版本
		}
	})
}

// Gate 在环境没装好或第一次使用没走完时画整窗的「第一次使用」，返回 true；否则什么都不画、返回 false。
func (s *S) Gate(c *ui.Context, h plugin.Host) bool {
	if s.boot == nil {
		s.boot = &BootStatus{Ready: false}
		s.Recheck(h)
	}
	if !s.bootKnown {
		ui.Box(c).Fill().Background(kit.Bg) // 还在检查：先空着
		return true
	}
	if s.boot.Ready && s.d.Settings().WizardDone {
		return false
	}
	s.wizard(c, h)
	return true
}

// N27（G3 第 3 轮 11-26：Windows 从安装到开局 15 次）：「账号密码」不放进第一次使用（掉登录时才用，到设置里填），省一次「跳过」
var steps = []string{"安装环境", "连接游戏", "游戏静音", "配置模型", "首次扫描"}

func (s *S) wizard(c *ui.Context, h plugin.Host) {
	if !s.boot.Ready {
		s.step = 0
	} else {
		// G3（11-26）：以管理员身份重新打开后向导从第 1 步重来——步数存进设置，重开接着走
		if !s.stepLoaded {
			s.stepLoaded = true
			if n := min(s.d.Settings().WizardStep, len(steps)-1); n > 0 { // 旧版存的步数可能多一步（原来有「账号密码」）
				s.step = n
			}
			s.savedStep = s.step
		}
		if s.step == 0 && s.installedNow { // 刚装好：不用再点「下一步」
			s.installedNow = false
			s.step = 1
		}
		if s.step != s.savedStep {
			st := s.d.Settings()
			st.WizardStep = s.step
			if s.d.Save(st, "") == nil {
				s.savedStep = s.step
			}
		}
	}
	ui.Row(c).Fill().Background(kit.Bg).AlignItems(ui.Stretch).Children(func() {
		ui.Column(c).Width(232).Shrink(0).Background(kit.Side).Padding(kit.S6, kit.S5).Gap(kit.S2).BorderColor(kit.Line).BorderWidth(0, kit.Hair, 0, 0).Children(func() {
			ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Padding(0, 0, kit.S5, 0).Children(func() {
				kit.Logo(c, 24)
				ui.Text(c, "初星助手").FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink)
			})
			ui.Text(c, "初始配置").FontSize(kit.FNote).TextColor(kit.Ink3).Padding(0, 0, kit.S2, 0)
			for i, st := range steps {
				ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S2, kit.S3).Radius(kit.R8).Background(map[bool]ui.Color{true: kit.BrandT, false: ui.Transparent}[i == s.step]).Children(func() {
					bg, fg := kit.CardBg, kit.Ink3
					if i < s.step {
						bg, fg = kit.BrandT, kit.WarnInk
					} else if i == s.step {
						bg, fg = kit.Primary_, kit.OnPrim // 当前步：和主按钮同色（白字过 AA）
					}
					ui.Column(c).Size(22, 22).Radius(11).Background(bg).Border(kit.Hair, kit.LineStr).Center().Children(func() {
						n := []string{"1", "2", "3", "4", "5", "6"}[i]
						if i < s.step {
							n = "✓"
						}
						ui.Text(c, n).FontSize(kit.FLabel).FontWeight(600).TextColor(kit.InkOf(fg))
					})
					ui.Text(c, st).FontSize(kit.FSmall).TextColor(kit.Ink)
				})
			}
			ui.Spacer(c)
			kit.Note(c, "所有设置均可在「设置」页随时调整。")
		})
		ui.Scroll(c).Grow(1).Padding(kit.S8, kit.S9).Gap(kit.S4).Children(func() {
			ui.Column(c).MaxWidth(600).Gap(kit.S4).Children(func() {
				ui.Text(c, steps[s.step]).FontSize(kit.FTitle).FontWeight(700).TextColor(kit.Ink)
				switch s.step {
				case 0:
					s.envSection(c, h)
				case 1:
					s.deviceSelection(c, h)
					// N5（G1 实测）：进这一步就自己试连一次，不用玩家先点「试连」
					if s.deviceOK == nil && !s.probing && s.probedAt.IsZero() {
						s.Probe(h)
					}
					kit.Note(c, gameHint()) // 按平台只写一句（11-30 critique：Mac、Windows 两套说明同时显示）
					s.deviceLine(c, h)
					// 没连上时「检测连接」是这一步的主按钮，「下一步」降成「先跳过」（11-30 critique：橙色主按钮在引导玩家跳过）
					if s.deviceConnected() {
						if kit.Secondary(c, "重新检测").Key("probe").AlignSelf(ui.Start).Disabled(s.probing).Clicked() {
							s.Probe(h)
						}
					} else {
						label := "检测连接"
						if s.probing {
							label = "检测中…"
						}
						if kit.PrimaryOff(c, label, s.probing).Key("probe").AlignSelf(ui.Start).Clicked() && !s.probing {
							s.Probe(h)
						}
						kit.Note(c, "暂时连不上也可以先跳过，之后在侧栏底部点击重试。")
					}
				case 2:
					kit.Note(c, "建议在游戏内「设置 → 声音」将 BGM、语音、音效调至 0（不影响系统音量）。")
					// N27：原来是勾「我在游戏里关好了」再点「下一步」两下，合成一下
					if kit.Primary(c, "已静音，下一步").Clicked() {
						s.sound = true
						s.step++
					}
				case 3:
					s.modelSection(c, h)
				case 4:
					kit.Note(c, "进入后将自动扫描账号卡片与回忆（仅读取画面），请保持游戏停在首页。也可先单独运行下方扫描项。")
					kit.Note(c, "游戏账号密码仅在自动重登时使用，稍后可在「设置 → 游戏与账号」填写。")
					for _, sc := range [][2]string{{"scan-supports", "扫描支援卡"}, {"scan-memories", "扫描回忆"}, {"scan-account", "读取首页数值"}, {"check-settings", "检查游戏设置"}} {
						if kit.Secondary(c, sc[1]).Clicked() {
							h.RunArgs(sc[1], []string{"run", "start", sc[0]})
						}
					}
				}
				// N5：模型这一步填了 Key（或已存过）就能点「下一步」：没测通时先存、再测，测通了自己进下一步。
				// 不要 Key 的（Codex / Claude 命令行、不使用模型）直接能点：点了先存再往下走（#267 审查：去掉「保存」后这三种存不下来）
				modelReady := s.testedOK() || !needsKey(s.provider) || strings.TrimSpace(s.key) != "" || s.d.Settings().HasKeys[s.provider] ||
					(s.d.Settings().HasKey && s.d.Settings().Provider == s.provider)
				canNext := []bool{s.boot.Ready, true, s.sound, modelReady && !s.busy, true}[s.step]
				if s.step == 3 && !canNext && !s.busy { // 点不了要写原因（11-30 critique）；放在按钮行上面，窄窗口不撑断按钮行（#267 审查）
					kit.Note(c, "先粘贴 API Key，或点「跳过」")
				}
				ui.Row(c).Gap(kit.S3).Padding(kit.S3, 0, 0, 0).Children(func() {
					if s.step > 0 && kit.Secondary(c, "上一步").Clicked() {
						s.step--
					}
					if s.step == 3 && kit.Secondary(c, "跳过").Clicked() {
						s.step++
					}
					skipConnect := s.step == 1 && !s.deviceConnected()
					if s.step < len(steps)-1 && s.step != 2 { // 「游戏静音」的「已静音，下一步」在正文里
						var next ui.Element
						if skipConnect {
							next = kit.Secondary(c, "先跳过").Key("wizard-next")
						} else {
							next = kit.PrimaryOff(c, "下一步", !canNext).Key("wizard-next")
						}
						if next.Clicked() && canNext {
							if s.step == 3 && !wizardTests(s.provider) { // 不使用模型：存下选择就往下走（没什么可测）
								s.saveModel()
								if !s.noteBad {
									s.step++
								}
							} else if s.step == 3 && !s.testedOK() { // 测通后改过表单也重新存、再测（不然改动被丢）
								s.saveAndTest(h, true)
							} else {
								s.step++
							}
						}
					} else if s.step == len(steps)-1 && kit.Primary(c, "开始使用").Clicked() {
						st := s.d.Settings()
						st.WizardDone = true
						_ = s.d.Save(st, "")
						if s.d.OnModelChanged != nil {
							s.d.OnModelChanged()
						}
						if s.d.OnWizardDone != nil {
							s.d.OnWizardDone()
						}
					}
				})
			})
		})
	})
}

// permNote：操作权限在对话框左下角切换（11-25 review「这个设置，我们放进对话框里吧，ui 同 codex」），这里只写现在是哪一档。
func (s *S) permNote(c *ui.Context) {
	cur := s.d.Settings().Permission
	if cur == "" {
		cur = "read"
	}
	name := cur
	for _, lv := range permLevels {
		if lv.id == cur {
			name = lv.name
		}
	}
	kit.Note(c, "当前档位：「"+name+"」。可在侧栏底部或 AI 助手输入框左下角随时切换。")
}

const (
	examEngineLabel         = "使用独立考试引擎（实验功能）"
	examEngineSeedlockLabel = "种子还原（会提前知道抽牌）"
	examUINetLabel          = "使用 UINet 出牌"
	examUINetResidentLabel  = "在后台常驻 UINet"
)

func (s *S) examUINetSection(c *ui.Context, st *Settings, changed *bool) {
	on := !st.ExamUINetOff
	ui.Row(c).Key("exam-uinet").Children(func() { ui.Checkbox(c, &on, examUINetLabel) })
	resident := on && st.ExamUINetResident
	shown := resident
	ui.Row(c).Key("exam-uinet-resident").Children(func() {
		ui.Checkbox(c, &resident, examUINetResidentLabel).Disabled(!on)
	})
	kit.Note(c, "开启后在后台预载 UINet 模型供后续培育复用，约占 240 MB 内存。")
	if !on != st.ExamUINetOff {
		st.ExamUINetOff, *changed = !on, true
	}
	if on && resident != shown {
		st.ExamUINetResident, *changed = resident, true
	}
}

// examEngineSection：独立考试出牌引擎（gakumas-engine）的两个开关。12-03 用户定：默认关、作为可选项；
// 打开后缺省不看种子（public-tree），种子还原是下面另一个开关，会反推随机种子、用了的对局单独标记、不算进正常战绩。
func (s *S) examEngineSection(c *ui.Context, st *Settings, changed *bool) {
	kit.Section(c, "考试出牌")
	s.examUINetSection(c, st, changed)
	on := st.ExamEngineGakumas
	// 本分支遵守不读种子规则，种子还原始终禁用（只允许 public-tree）。
	seed := false
	ui.Row(c).Key("exam-engine").Children(func() { ui.Checkbox(c, &on, examEngineLabel) })
	kit.Note(c, "可选的实验功能，默认关闭，关闭时用内置搜索出牌。开启后只用画面上看得到的信息；引擎随运行环境一起装好，勾选就能用；没装好时自动用内置出牌（可在「运行环境」里重装一次补上）。")
	ui.Row(c).Key("exam-engine-seedlock").Children(func() {
		ui.Checkbox(c, &seed, examEngineSeedlockLabel).Disabled(true)
	})
	kit.Note(c, "本分支遵守不读种子规则，已禁用种子还原，仅使用 public-tree。")
	if on != st.ExamEngineGakumas || st.ExamEngineSeedlock {
		st.ExamEngineGakumas, st.ExamEngineSeedlock, *changed = on, false, true
	}
}

const gkmsLabel = "装了 GKMS 时，育成用 GKMS 的路线和选卡"

// gkmsSection：随包 GKMS 育成插件的开关（缺省开；本机没装 GKMS 时不起作用）。
func (s *S) gkmsSection(c *ui.Context, st *Settings, changed *bool) {
	kit.Section(c, "育成（GKMS）")
	on := !st.GkmsOff
	ui.Row(c).Key("gkms-produce").Children(func() { ui.Checkbox(c, &on, gkmsLabel) })
	kit.Note(c, "默认开。初的选行动按 GKMS 路线规划；选卡、换卡、删卡、强化，以及相談和轮间里买卡，按 GKMS 选卡包。"+
		"要先在本机装 GKMS（作者 yuzeis），没装时这一项不起作用；算不了的步交回内置。")
	if on == st.GkmsOff {
		st.GkmsOff, *changed = !on, true
	}
}

const formationReservedLabel = "开局用固定编成位 18–20"

const (
	memorySlicesLabel     = "回忆分组增量扫描"
	memoryScanResumeLabel = "回忆扫描从断点接着扫"
	scanBeforeStartLabel  = "开局前自动补扫回忆"
)

// scanSection：回忆分组增量扫描（D10 缺省开）、从断点接着扫（#454 缺省开）、开局前自动补扫（缺省关）三个开关（设计 5.6 / D4，#116 审查重要 5）。
func (s *S) scanSection(c *ui.Context) {
	st := s.d.Settings()
	slices := !st.MemorySlicesOff // D10：缺省开
	ui.Row(c).Key("memory-slices").Children(func() {
		ui.Checkbox(c, &slices, memorySlicesLabel)
	}).Tooltip("按流派 × 模式分 12 组增量扫描；首次进入走一键全收集。扫描期间会临时调整排序与筛选，完成后恢复。")
	kit.Note(c, "仅补扫新增回忆，扫描后恢复默认排序。")
	resume := !st.MemoryScanResumeOff // #454：缺省开
	ui.Row(c).Key("memory-scan-resume").Children(func() {
		ui.Checkbox(c, &resume, memoryScanResumeLabel)
	}).Tooltip("需开启上方分组增量扫描。某组没读完就停了（停止、超时、出错）时，下次核对列表没变后从停下的地方接着读；一键全收集全读（--full）中途停了再点时，12 小时内读完的组不再重读。按入手时间排序，排序核对不上时从头读。")
	kit.Note(c, "中途停下的分组下次接着读，不从头再来。")
	before := st.ScanBeforeStart
	ui.Row(c).Key("scan-before-start").Children(func() {
		ui.Checkbox(c, &before, scanBeforeStartLabel)
	}).Tooltip("需开启上方分组增量扫描。开新局前若相关回忆超过 1 天未扫则自动补扫；超时 3 分钟先开局，局后再补。")
	kit.Note(c, "需开启上方增量扫描；超过 1 天未扫时自动补扫（限时 3 分钟）。")
	if slices == st.MemorySlicesOff || resume == st.MemoryScanResumeOff || before != st.ScanBeforeStart {
		st.MemorySlicesOff, st.MemoryScanResumeOff, st.ScanBeforeStart = !slices, !resume, before
		_ = s.d.Save(st, "")
	}
}

const (
	produceAILabel = "育成兜底"
	assistantLabel = "通用助手"
	aiShotsLabel   = "出错分析附截图"
)

// aiModeSection：AI 两种模式（设计 2026-12-04），缺省都开，取消勾选才记 produce_ai_off / assistant_off。
func (s *S) aiModeSection(c *ui.Context) {
	st := s.d.Settings()
	produce, assistant := !st.ProduceAIOff, !st.AssistantOff
	ui.Row(c).Key("ai-produce").Children(func() {
		ui.Checkbox(c, &produce, produceAILabel)
	}).Tooltip("一局育成里规则和模拟拿不准的时候问模型（选行动、抓卡、认不出的画面、考试出牌）。关掉后育成只按规则和算法打，不花模型钱。")
	kit.Note(c, "育成里拿不准时问模型；关掉则只按规则和算法打。")
	ui.Row(c).Key("ai-assistant").Children(func() {
		ui.Checkbox(c, &assistant, assistantLabel)
	}).Tooltip("AI 助手对话；任务出错时自动查看原因、给出修复步骤。关掉后对话不调模型，出错也不自动分析。")
	kit.Note(c, "AI 助手对话，任务出错时自动分析原因并给出修复步骤。")
	shots := !st.ErrorShotsToModelOff
	ui.Row(c).Key("ai-shots").Children(func() {
		ui.Checkbox(c, &shots, aiShotsLabel)
	}).Tooltip("分析出错时把出错时的游戏画面作为图片发给模型。截图里可能有你的昵称和 ID；模型不支持看图时会自动只发文字。")
	kit.Note(c, "把出错时的游戏画面发给模型一起看（画面里可能有昵称和 ID）。")
	if produce == st.ProduceAIOff || assistant == st.AssistantOff || shots == st.ErrorShotsToModelOff {
		st.ProduceAIOff, st.AssistantOff, st.ErrorShotsToModelOff = !produce, !assistant, !shots
		_ = s.d.Save(st, "")
	}
}

func (s *S) deviceLine(c *ui.Context, h plugin.Host) {
	text := s.device
	if text == "" {
		text = "未检测连接"
	}
	col := kit.Ink2
	if s.deviceOK != nil && *s.deviceOK {
		col = kit.GoodInk
	} else if s.deviceOK != nil {
		col = kit.BadInk
	}
	// 这一行本身点不了：页面上不写「（点击重试）」（那是侧栏底部那行的说法，11-30 critique）
	ui.Text(c, strings.TrimSuffix(text, "（点击重试）")).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.InkOf(col))
	if it, ok := s.doctor["platform"]; ok && it.OK != nil && !*it.OK {
		kit.Note(c, it.Detail+"　"+it.Next)
		if it.NeedAccessibility {
			// N101：申请权限（系统弹窗并把初星助手加进列表）再打开系统设置的辅助功能页；开好后上面的重测自己连上
			if kit.Secondary(c, "打开系统设置").Key("open-accessibility").Label("打开系统设置").Clicked() {
				s.axAskedAt = h.Now()
				h.Go(func() func() {
					_ = h.Call(context.Background(), []string{"doctor", "--ask-accessibility"})
					// 申请完马上试连一次：设置页（向导已走完）点的也会接着自动重测（N101 审查：原来设置页点了不重测）
					return func() { s.Probe(h) }
				})
			}
		}
		if it.NeedAdmin && s.d.RelaunchAdmin != nil && h.LiveJob() == "" { // 有任务在跑时不给（重开会停掉它，#140 review）
			if kit.Secondary(c, "以管理员身份重新打开").Key("relaunch-admin").Label("以管理员身份重新打开").Clicked() {
				s.relaunchErr = ""
				if err := s.d.RelaunchAdmin(); err != nil {
					s.relaunchErr = err.Error()
				}
			}
			if s.relaunchErr != "" {
				kit.Note(c, s.relaunchErr)
			}
		}
	}
}

func (s *S) runDmmAction(h plugin.Host, action string) {
	if s.d.DmmComponent == nil || s.dmmBusy {
		return
	}
	s.dmmBusy = true
	s.dmmNote, s.dmmNoteBad = "", false
	dir := strings.TrimSpace(s.dmmDir)
	takeover := s.dmmTakeover
	h.Go(func() func() {
		st, err := s.d.DmmComponent(context.Background(), action, dir, takeover)
		return func() {
			s.dmmBusy = false
			s.dmmStatus = &st
			s.dmmTakeover = false
			if err != nil {
				s.dmmNote, s.dmmNoteBad = err.Error(), true
				return
			}
			if !st.OK {
				msg := st.Error
				if msg == "" && (len(st.Conflicts) > 0 || len(st.NonJpConflicts) > 0) {
					msg = "存在冲突文件：" + strings.Join(append(append([]string{}, st.Conflicts...), st.NonJpConflicts...), "、")
				}
				if msg == "" {
					msg = "操作未完成（状态：" + st.Status + "）"
				}
				s.dmmNote, s.dmmNoteBad = msg, true
				return
			}
			s.dmmNoteBad = false
			if st.Status != "" {
				s.dmmNote = "当前组件状态：" + st.Status
			} else {
				s.dmmNote = "检查完成"
			}
		}
	})
}

func (s *S) dmmSection(c *ui.Context, h plugin.Host) {
	if !s.dmmDirLoaded {
		s.dmmDirLoaded = true
		s.dmmDir = s.d.Settings().DmmGameDir
	}
	curSt := s.d.Settings()
	curLocale, locErr := NormalizeDmmLocale(curSt.DmmLocale)
	if locErr != nil {
		ui.Text(c, "DMM 语言配置无效（当前值："+curSt.DmmLocale+"）："+locErr.Error()).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.InkOf(kit.BadInk)).Wrap()
		ui.Row(c).Gap(kit.S2).Wrap().Key("dmm-locale-fix").Children(func() {
			ui.Text(c, "游戏界面语言").FontSize(kit.FSmall).TextColor(kit.Ink2)
			for _, opt := range []struct{ label, val string }{
				{"切换为日文原版", "ja"},
				{"切换为简体中文（GakuLocalify）", "zh-CN"},
			} {
				if kit.Secondary(c, opt.label).Disabled(s.dmmBusy).Clicked() {
					nextSt := curSt
					nextSt.DmmLocale = opt.val
					if err := s.d.Save(nextSt, ""); err != nil {
						s.dmmNote, s.dmmNoteBad = err.Error(), true
					} else {
						curLocale, locErr = opt.val, nil
						s.dmmNote, s.dmmNoteBad = "已修正 DMM 语言配置为 "+opt.val, false
					}
				}
			}
		})
	} else {
		locIdx := 0
		if curLocale == "zh-CN" {
			locIdx = 1
		}
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Key("dmm-locale").Children(func() {
			ui.Text(c, "游戏界面语言").FontSize(kit.FSmall).TextColor(kit.Ink2)
			ui.Segmented(c, &locIdx, "日文原版", "简体中文（GakuLocalify）")
		})
		wantLocale := "ja"
		if locIdx == 1 {
			wantLocale = "zh-CN"
		}
		// 切换语言仅保存助手配置，绝不卸载或停用玩家的汉化插件。
		if wantLocale != curLocale && !s.dmmBusy {
			nextSt := curSt
			nextSt.DmmLocale = wantLocale
			if err := s.d.Save(nextSt, ""); err != nil {
				s.dmmNote, s.dmmNoteBad = err.Error(), true
			} else {
				curLocale = wantLocale
				if wantLocale == "zh-CN" {
					s.dmmNote, s.dmmNoteBad = "已切换为简体中文（GakuLocalify），请先运行只读检查核对组件与资源状态", false
				} else {
					s.dmmNote, s.dmmNoteBad = "已切换为日文原版模式（不会卸载或停用你的汉化插件；未验收中文界面仍会被拦截）", false
				}
			}
		}
	}
	if locErr != nil {
		ui.Text(c, "中文兼容性状态：需要人工接管").FontSize(kit.FSmall).FontWeight(600).TextColor(kit.InkOf(kit.BadInk)).Wrap()
	} else if curLocale == "zh-CN" {
		stageLabel := DmmStageLabel(s.dmmStatus)
		stageCol := kit.WarnInk
		if stageLabel == "可以运行" {
			stageCol = kit.GoodInk
		} else if stageLabel == "需要人工接管" {
			stageCol = kit.BadInk
		}
		ui.Text(c, "中文兼容性状态："+stageLabel).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.InkOf(stageCol)).Wrap()
		kit.Note(c, "仅允许已核定的 Hosted GakuLocalify 组合（GakuLoader v1.2.2 + GakuAutoTools + GakuLocalify v3.6.2+gaku.2）。首次启用前请先点「安装前检查」查看只读迁移预览；备份位置为 HIRO_HOME/dmm-ledger/dmm-backups，绝不删除原旧版目录或个人覆盖。")
		if s.dmmStatus != nil && s.dmmStatus.MigrationState != "" {
			kit.Note(c, "迁移检测结果："+s.dmmStatus.MigrationState)
		}
		if s.dmmStatus != nil && s.dmmStatus.BackupPath != "" {
			kit.Note(c, "备份位置："+s.dmmStatus.BackupPath)
		}
	} else {
		kit.Note(c, "关闭中文自动化不会卸载或停用你的汉化插件；日文模式下检测到未验收中文界面或汉化插件时将继续拦截操作。")
	}
	ui.Row(c).Gap(kit.S2).Children(func() {
		ui.TextInput(c, &s.dmmDir).Placeholder("自动读取 dmmgame.cnf，也可填游戏目录如 E:\\game\\gakumas").FontSize(kit.FSmall).Grow(1)
		if kit.Secondary(c, "保存游戏目录").Key("save-dmm-dir").Disabled(s.dmmBusy).Clicked() {
			st := s.d.Settings()
			st.DmmGameDir = strings.TrimSpace(s.dmmDir)
			if err := s.d.Save(st, ""); err != nil {
				s.dmmNote, s.dmmNoteBad = err.Error(), true
			} else {
				s.dmmNote, s.dmmNoteBad = "已保存 DMM 游戏目录", false
			}
		}
	})
	if s.d.DmmComponent == nil {
		return
	}
	if s.dmmStatus != nil {
		label := "账本状态：" + s.dmmStatus.Status
		if s.dmmStatus.ManifestID != "" {
			label += "（" + s.dmmStatus.ManifestID + "）"
		}
		col := kit.Ink2
		if s.dmmStatus.Status == "committed" {
			col = kit.GoodInk
		} else if s.dmmStatus.Status == "pending_verify" || s.dmmStatus.Status == "applying" {
			col = kit.WarnInk
		}
		ui.Text(c, label).FontSize(kit.FSmall).TextColor(kit.InkOf(col)).Wrap()
	}
	hasJob := h.LiveJob() != ""
	ui.Row(c).Gap(kit.S2).Wrap().Children(func() {
		if kit.Secondary(c, "检查组件状态").Key("dmm-status").Disabled(s.dmmBusy).Clicked() {
			s.runDmmAction(h, "status")
		}
		if kit.Secondary(c, "安装前检查").Key("dmm-preflight").Disabled(s.dmmBusy || hasJob).Clicked() {
			s.runDmmAction(h, "preflight")
		}
		if kit.Secondary(c, "安装组件").Key("dmm-install").Disabled(s.dmmBusy || hasJob).Clicked() {
			s.dmmTakeover = false
			s.runDmmAction(h, "install")
		}
		if kit.Secondary(c, "验证并提交").Key("dmm-verify").Disabled(s.dmmBusy || hasJob).Clicked() {
			s.runDmmAction(h, "verify")
		}
		if kit.Secondary(c, "恢复未完成事务").Key("dmm-recover").Disabled(s.dmmBusy || hasJob).Clicked() {
			s.runDmmAction(h, "recover")
		}
		if kit.Secondary(c, "回滚组件版本").Key("dmm-rollback").Disabled(s.dmmBusy || hasJob).Clicked() {
			s.runDmmAction(h, "rollback")
		}
	})
	if s.dmmStatus != nil && len(s.dmmStatus.NonJpConflicts) > 0 {
		ui.Text(c, "检测到非原版日文插件冲突（"+strings.Join(s.dmmStatus.NonJpConflicts, "、")+"），请先手动移除后重试").FontSize(kit.FSmall).TextColor(kit.InkOf(kit.BadInk)).Wrap()
	} else if s.dmmStatus != nil && len(s.dmmStatus.Conflicts) > 0 {
		ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
			if kit.Secondary(c, "确认接管并安装").Key("dmm-takeover-install").Disabled(s.dmmBusy || hasJob).Clicked() {
				s.dmmTakeover = true
				s.runDmmAction(h, "install")
			}
			ui.Text(c, "冲突文件："+strings.Join(s.dmmStatus.Conflicts, "、")).FontSize(kit.FSmall).TextColor(kit.InkOf(kit.WarnInk)).Wrap()
		})
	} else if s.dmmStatus != nil && len(s.dmmStatus.ModifiedPaths) > 0 {
		ui.Text(c, "检测到用户改动文件（"+strings.Join(s.dmmStatus.ModifiedPaths, "、")+"），已原样保留").FontSize(kit.FSmall).TextColor(kit.InkOf(kit.BadInk)).Wrap()
	}
	if s.dmmNote != "" {
		col := kit.GoodInk
		if s.dmmNoteBad {
			col = kit.BadInk
		}
		ui.Text(c, s.dmmNote).FontSize(kit.FSmall).TextColor(kit.InkOf(col)).Wrap()
	}
}

// ---- 环境 ----

func (s *S) envSection(c *ui.Context, h plugin.Host) {
	b := s.boot
	if b.Ready {
		ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
			ui.Icon(c, kit.IcCheck).FontSize(kit.IconS).TextColor(kit.GoodInk)
			ui.Text(c, "运行环境已就绪").FontSize(kit.FSmall).TextColor(kit.Ink)
		})
		s.ocrLine(c)
		s.behindLine(c, h)
		if n := len(s.bootLines); n > 0 { // 「更新运行环境」的进度和结果（装好的时候没有别的输出，G5）
			ui.Text(c, strings.Join(s.bootLines[max(0, n-12):], "\n")).Font(kit.Mono).FontSize(kit.FTag).TextColor(kit.Ink2).Padding(kit.S3).Radius(kit.R8).Background(kit.Surface2).Wrap()
		}
		if !s.booting {
			s.dataSection(c, h)
		}
		if kit.Secondary(c, "更新资料库").AlignSelf(ui.Start).Disabled(s.busy).Clicked() {
			s.busy = true
			h.Go(func() func() {
				r := h.Call(context.Background(), []string{"catalog", "sync"})
				return func() {
					s.busy = false
					s.setNote(r, "资料库已更新")
				}
			})
		}
		s.noteLine(c)
		return
	}
	kit.Note(c, "首次使用需自动安装运行环境（无需手动安装 Python）：")
	for _, st := range b.Steps {
		ui.Text(c, "· "+st).FontSize(kit.FSmall).TextColor(kit.Ink2)
	}
	if b.Err != "" {
		ui.Text(c, b.Err).FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
	}
	label := "安装"
	if s.booting {
		label = "安装中…"
	}
	if kit.Primary(c, label).Disabled(s.booting || b.Err != "").Clicked() {
		s.installEnv(h)
	}
	// 磁盘不够等错误是打开时算的：清完空间点这里重算，不用关掉重开（N25，G1 第 3 轮 11-26）
	if b.Err != "" && !s.booting && kit.Secondary(c, "重新检查").Key("boot-recheck").Clicked() {
		s.Recheck(h)
	}
	if n := len(s.bootLines); n > 0 {
		ui.Text(c, strings.Join(s.bootLines[max(0, n-30):], "\n")).Font(kit.Mono).FontSize(kit.FTag).TextColor(kit.Ink2).Padding(kit.S3).Radius(kit.R8).Background(kit.Surface2).Wrap()
	}
}

// ocrLine 写现在用哪个文字识别后端（doctor 的 ocr 项，随试连游戏一起读到；还没读到时不画）。
// SIMD 没装好时用 RapidOCR，识别慢一些：告诉用户怎么再装一次。
func (s *S) ocrLine(c *ui.Context) {
	s.devMu.Lock()
	it, ok := s.doctor["ocr"]
	s.devMu.Unlock()
	if !ok {
		return
	}
	col := kit.Ink2
	if it.OK != nil && !*it.OK {
		col = kit.Bad
	}
	ui.Text(c, "文字识别："+it.Detail).FontSize(kit.FSmall).TextColor(kit.InkOf(col)).Wrap()
	if it.Next != "" && it.OK != nil && !*it.OK {
		kit.Note(c, it.Next)
	}
}

// behindLine：程序和界面版本不一致时（装了新安装包，HIRO_HOME/src 还是旧的），说清楚并给「更新运行环境」（G5）。
func (s *S) behindLine(c *ui.Context, h plugin.Host) {
	if s.d.BootUpgrade == nil {
		return
	}
	text := s.boot.Behind
	if text == "" && s.d.Runtime != nil && s.d.Runtime().Source == "local" && s.d.AppUpdate != nil && s.d.AppUpdate.Version() != "" {
		// 本机代码（tools/desktop/local-update.sh）：平时不算「不一致」，但要给换回发布版的入口（#224 评审第 4 条）
		text = "运行环境是本机代码：可以换成和界面同版本（" + s.d.AppUpdate.Version() + "）的发布版。"
	}
	if text == "" {
		return
	}
	ui.Text(c, text).FontSize(kit.FSmall).TextColor(kit.WarnInk).Wrap()
	live := h.LiveJob() != "" || h.Pending() // 点了「开始」、任务还没起来的那一小段也算（#204 CodeRabbit）
	label := "更新运行环境"
	if s.booting {
		label = "更新中…"
	}
	// 游戏数据正在更新时也不能点：升级会换掉源码和 .venv，还会撞上 hiro data update 的锁（#230 评审）
	busy := s.booting || live || s.data.updating
	if kit.Primary(c, label).Key("upgrade-env").Disabled(busy).Clicked() && !busy {
		s.upgradeEnv(h)
	}
	if live {
		kit.Note(c, "当前有任务运行中，请结束后再更新。")
	} else if s.data.updating {
		kit.Note(c, "游戏数据正在更新，完成后再更新运行环境。")
	}
}

func (s *S) upgradeEnv(h plugin.Host) {
	s.booting = true
	s.bootLines = nil
	h.Go(func() func() {
		err := s.d.BootUpgrade(context.Background(), func(line string) {
			h.Go(func() func() { return func() { s.bootLines = append(s.bootLines, line) } })
		})
		return func() {
			s.booting = false
			if err != nil {
				s.bootLines = append(s.bootLines, "更新失败："+err.Error()+"（已保留原环境，可稍后重试）")
			} else {
				s.bootLines = append(s.bootLines, "更新完成：运行环境已与客户端同步")
			}
			s.Recheck(h)
			s.refreshOcr(h)
		}
	})
}

func (s *S) installEnv(h plugin.Host) {
	s.booting = true
	s.bootLines = nil
	h.Go(func() func() {
		err := s.d.BootRun(context.Background(), func(line string) {
			h.Go(func() func() { return func() { s.bootLines = append(s.bootLines, line) } })
		})
		return func() {
			s.booting = false
			if err != nil {
				s.bootLines = append(s.bootLines, "安装失败："+err.Error())
			} else {
				s.installedNow = true
			}
			s.Recheck(h)
			s.refreshOcr(h) // 装好 SIMD 之后，「文字识别」那行不能还是装之前读到的
		}
	})
}

// refreshOcr 重新读文字识别后端：调不连游戏的 doctor，只更新 ocr 项（platform 等项留着试连时读到的）。
// 不看 deviceOK，游戏试连过与否都刷。
func (s *S) refreshOcr(h plugin.Host) {
	h.Go(func() func() {
		var d struct {
			Items []doctorItem `json:"items"`
		}
		err := h.Call(context.Background(), []string{"doctor"}).Decode(&d)
		return func() {
			if err != nil {
				return
			}
			s.devMu.Lock()
			defer s.devMu.Unlock()
			for _, it := range d.Items {
				if it.ID == "ocr" {
					if s.doctor == nil {
						s.doctor = map[string]doctorItem{}
					}
					s.doctor[it.ID] = it
				}
			}
		}
	})
}

// ---- 模型 ----

func (s *S) fillForm() {
	st := s.d.Settings()
	key := st.Provider + "|" + st.Model + "|" + st.BaseURL
	if s.formFor == key {
		return
	}
	s.formFor = key
	s.provider, s.model, s.baseURL = st.Provider, st.Model, st.BaseURL
	if s.provider == "" {
		s.provider = "deepseek"
	}
}

func (s *S) preset(id string) (Preset, bool) {
	for _, p := range s.d.Providers() {
		if p.ID == id {
			return p, true
		}
	}
	return Preset{}, false
}

func (s *S) modelSection(c *ui.Context, h plugin.Host) {
	s.fillForm()
	kit.Section(c, "服务商")
	ids := []string{}
	for _, p := range s.d.Providers() {
		ids = append(ids, p.ID)
	}
	ids = append(ids, "codex", "claude", "none")
	ui.Row(c).Gap(kit.S2).Wrap().Children(func() {
		for _, id := range ids {
			b := ui.Button(c, ProviderLabel(id)).Key("prov-"+id).FontSize(kit.FNote).Padding(kit.S1, kit.S3).Radius(99)
			if id == s.provider {
				b = b.Background(kit.BrandT).TextColor(kit.WarnInk).Border(kit.Hair, kit.Warn)
			} else {
				b = b.Background(kit.CardBg).TextColor(kit.Ink2).Border(kit.Hair, kit.Line)
			}
			if b.Clicked() {
				s.provider, s.models, s.copiedURL = id, nil, "" // 换服务商：「已复制」复原（#271 复审）
				if p, ok := s.preset(id); ok {
					s.model = p.DefaultModel
				}
			}
		}
	})
	p, api := s.preset(s.provider)
	switch {
	case s.provider == "codex" || s.provider == "claude":
		kit.Note(c, "使用本机已登录的 "+ProviderLabel(s.provider)+"，敏感操作仍受权限档位控制。")
	case s.provider == "none":
		kit.Note(c, "不使用模型时可正常使用全部页面功能与 / 命令。")
	case api:
		if s.provider == "custom" {
			kit.Section(c, "接口地址")
			ui.TextInput(c, &s.baseURL).Placeholder("https://…/v1").FontSize(kit.FSmall)
		}
		kit.Section(c, "模型")
		ui.Row(c).Gap(kit.S3).Children(func() {
			ui.TextInput(c, &s.model).Placeholder("模型名，如 deepseek-chat").FontSize(kit.FSmall).Grow(1)
			if kit.Secondary(c, "获取列表").Disabled(s.busy).Clicked() {
				s.listModels(h)
			}
		})
		if len(s.models) > 0 {
			ui.Row(c).Gap(kit.S2).Wrap().Children(func() {
				for _, m := range s.models {
					if kit.Ghost(c.Key("m-"+m), m).Clicked() {
						s.model = m
					}
				}
			})
		}
		kit.Section(c, "API Key")
		has := s.d.Settings().HasKey && s.d.Settings().Provider == s.provider
		ph := "粘贴 API Key"
		if has {
			ph = "已保存，输入新值可覆盖"
		}
		ui.TextInput(c, &s.key).Password().Placeholder(ph).FontSize(kit.FSmall).Label("API Key")
		if p.KeyURL != "" {
			// 点开就去申请 Key 的页面（11-30 改后 critique P1：原来只能选中复制）。链接文字选不中，旁边给「复制」（#271 审查）
			ui.Row(c).Gap(kit.S1).AlignItems(ui.Center).Wrap().Children(func() {
				ui.Text(c, "获取地址：").FontSize(kit.FNote).TextColor(kit.Ink3)
				ui.Link(c, p.KeyURL, p.KeyURL).FontSize(kit.FNote).TextColor(kit.BrandInk).Tooltip("在浏览器里打开")
				label := "复制"
				if s.copiedURL == p.KeyURL {
					label = "已复制"
				}
				if kit.Ghost(c.Key("copy-key-url"), label).Label("复制获取地址").Clicked() {
					c.WriteClipboard(p.KeyURL)
					s.copiedURL = p.KeyURL
					c.Announce("已复制获取地址") // 读屏用户也听得到（#271 CodeRabbit）
				}
			})
		}
		kit.Note(c, "API Key 仅保存在本机，不会上传或写入日志。")
	}
	if !s.d.Settings().WizardDone {
		// 向导里「下一步」本身会先存再测、测通了自己往下走：「保存」「测试连接」都不放（11-30 critique；N92 G3r3：
		// 摆着「测试连接」小白会先点它再点「下一步」，多一下，测完多出的「模型回答」一行还把「下一步」挤下去）
		if wizardTests(s.provider) {
			kit.Note(c, "点「下一步」会先测这个模型能不能用，能用就自动进下一步。")
		}
		s.noteLine(c)
		return
	}
	ui.Row(c).Gap(kit.S3).Children(func() {
		if kit.Primary(c, "保存").Key("save-model").Label("保存模型设置").Disabled(s.busy).Clicked() {
			s.saveModel()
		}
		if kit.Secondary(c, "测试连接").Disabled(s.busy).Clicked() {
			s.saveAndTest(h, false)
		}
	})
	s.noteLine(c)
}

// saveAndTest 存模型设置再测一次；advance 时（向导里点「下一步」）测通了自己进下一步，测不通留在这一步、写原因。
func (s *S) saveAndTest(h plugin.Host, advance bool) {
	s.saveModel()
	if s.noteBad {
		return // 没存上：原因已经写在下面
	}
	s.busy = true
	tested := s.formKey() // 测的是这一份；测试期间玩家改了表单，就不按旧结果自动往下走（CodeRabbit #105）
	h.Go(func() func() {
		ok, msg := s.d.Test(context.Background())
		return func() {
			same := s.formKey() == tested
			s.busy, s.modelOK, s.modelOKFor, s.note, s.noteBad = false, ok && same, tested, msg, !ok
			if ok && !same {
				s.note = "测试期间改了设置，再点一次「下一步」测新的"
			}
			if ok && same && advance && s.step == 3 {
				s.step++
			}
		}
	})
}

// formKey 是模型表单现在的样子（服务商、模型、地址、输入框里没保存的 Key），用来判断测试结果是不是这一份的。
// 保存时 Key 输入框会清空：测试期间又粘了 Key，这里就和开始测时不一样（CodeRabbit #105）。只在内存里比，不落盘。
func (s *S) formKey() string {
	return s.provider + "\x00" + strings.TrimSpace(s.model) + "\x00" + strings.TrimSpace(s.baseURL) + "\x00" + strings.TrimSpace(s.key)
}

// testedOK：测通了，而且测的就是现在这一份表单。
func (s *S) testedOK() bool {
	return s.modelOK && s.modelOKFor == s.formKey()
}

func (s *S) saveModel() {
	st := s.d.Settings()
	st.Provider, st.Model, st.BaseURL = s.provider, strings.TrimSpace(s.model), strings.TrimSpace(s.baseURL)
	s.modelOK = false          // 存了就作废上一次测通（之后可能换回和测通时一样的表单，存着的却是别的，CodeRabbit #267）；saveAndTest 测通后会重新置上
	if !needsKey(s.provider) { // 命令行类、不使用模型没有模型名这一项：别带着上一家的模型名存（侧栏会写「不使用模型 · deepseek-chat」，#267 复审）
		st.Model, st.BaseURL = "", ""
	}
	key := strings.TrimSpace(s.key)
	s.key = ""
	if err := s.d.Save(st, key); err != nil {
		s.note, s.noteBad = err.Error(), true
		return
	}
	s.formFor = ""
	s.note, s.noteBad = "已保存", false
	if s.d.OnModelChanged != nil {
		s.d.OnModelChanged()
	}
}

func (s *S) listModels(h plugin.Host) {
	s.busy = true
	prov, base, key := s.provider, s.baseURL, s.key
	h.Go(func() func() {
		ms, err := s.d.Models(context.Background(), prov, base, key)
		return func() {
			s.busy = false
			if err != nil {
				s.note, s.noteBad = err.Error(), true
				return
			}
			s.models = ms
		}
	})
}

func (s *S) setNote(r hiroapi.Result, okText string) {
	if r.OK {
		s.note, s.noteBad = okText, false
		return
	}
	s.note, s.noteBad = "出错了", true
	if r.Error != nil {
		s.note = r.Error.Message + "　" + r.Error.Hint
	}
}

func (s *S) noteLine(c *ui.Context) {
	if s.note == "" {
		return
	}
	col := kit.Good
	if s.noteBad {
		col = kit.Bad
	}
	ui.Text(c, s.note).FontSize(kit.FNote).TextColor(kit.InkOf(col)).Wrap()
}

// ---- 账号密码 ----

var secrets = [][2]string{{"game-account", "游戏账号"}, {"game-password", "游戏密码"}}

func (s *S) secretsSection(c *ui.Context, h plugin.Host) {
	kit.Note(c, "仅在游戏掉线重登时自动填充（复制到剪贴板，45 秒后自动清空），界面与日志均不显示明文。")
	for _, sc := range secrets {
		name, label := sc[0], sc[1]
		v := s.secretVals[name]
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
			ui.Text(c, label).FontSize(kit.FSmall).TextColor(kit.Ink).Width(64)
			ph := "未保存"
			if s.secretSet[name] {
				ph = "已保存，输入新值可覆盖"
			}
			ui.TextInput(c, &v).Password().Placeholder(ph).FontSize(kit.FSmall).Grow(1).Label(label)
			s.secretVals[name] = v
			if kit.Secondary(c, "保存").Key("secret-" + name).Label("保存" + label).Disabled(strings.TrimSpace(v) == "").Clicked() {
				val := v
				s.secretVals[name] = ""
				h.Go(func() func() {
					r := s.d.SetSecret(context.Background(), name, val)
					return func() {
						if r.OK {
							s.secretSet[name] = true
							s.secretNote = label + "已保存"
						} else if r.Error != nil {
							s.secretNote = r.Error.Message
						}
					}
				})
			}
		})
	}
	if s.secretNote != "" {
		kit.Note(c, s.secretNote)
	}
}

// ---- 设置面板 ----

func (s *S) panel(c *ui.Context, h plugin.Host, route string) {
	if route == "storage" {
		s.storagePanel(c, h)
		return
	}
	if route != s.lastRoute {
		s.lastRoute = route
		switch route {
		case "model":
			s.tab = 1
		case "game":
			s.tab = 2
		case "env":
			s.tab = 3
		case "general":
			s.tab = 0
		}
	}
	kit.Tabs(c, "settings-tab", &s.tab, "常规与培育", "AI 模型", "游戏与账号", "运行环境")
	if s.tab != 3 {
		s.data.seen = false // 下次打开运行环境页再查一次游戏数据
	}
	if s.tab != 3 {
		s.reinstallAsk = false // 切走「运行环境」分页：等确认的重装提示收起（#272 复审）
	}
	switch s.tab {
	case 0:
		ui.Text(c, "界面").FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink)
		s.openInSection(c)
		s.cardViewSection(c)
		ui.Text(c, "操作权限").FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink).Padding(kit.S3, 0, 0, 0)
		s.permNote(c)
		ui.Text(c, "培育").FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink).Padding(kit.S3, 0, 0, 0)
		s.produceSection(c)
		ui.Text(c, "扫描").FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink).Padding(kit.S3, 0, 0, 0)
		s.scanSection(c)
		ui.Text(c, "存储空间").FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink).Padding(kit.S3, 0, 0, 0)
		kit.Note(c, "对局截图默认不保存。占用统计、按任务删除见「存储空间」页。")
		if kit.Secondary(c, "打开存储空间").Key("open-storage").Clicked() {
			h.OpenPanel("settings", "storage")
		}
	case 1:
		ui.Text(c, "AI 模型").FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink)
		kit.Note(c, "用于 AI 助手对话及培育疑难决策；不配置亦可正常使用全部页面功能。")
		s.modelSection(c, h)
		ui.Text(c, "AI 用在哪").FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink).Padding(kit.S3, 0, 0, 0)
		s.aiModeSection(c)
	case 2:
		s.deviceSelection(c, h)
		ui.Text(c, "游戏连接").FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink)
		s.deviceLine(c, h)
		if kit.Secondary(c, "检测连接").Key("probe").Disabled(s.probing || h.LiveJob() != "").Clicked() {
			s.Probe(h)
		}
		if runtime.GOOS == "windows" || s.d.DmmComponent != nil {
			ui.Text(c, "Windows DMM 目录与组件").FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink).Padding(kit.S3, 0, 0, 0)
			s.dmmSection(c, h)
		}
		ui.Text(c, "游戏账号密码（可选）").FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink).Padding(kit.S3, 0, 0, 0)
		s.secretsSection(c, h)
		if s.d.StationPanel != nil {
			s.d.StationPanel(c, h)
		}
	case 3:
		ui.Text(c, "版本与更新").FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink)
		s.updateSection(c, h)
		ui.Text(c, "运行环境").FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink).Padding(kit.S3, 0, 0, 0)
		if s.boot == nil {
			s.boot = &BootStatus{}
			s.Recheck(h)
		}
		s.envSection(c, h)
		// 游戏数据正在更新时也不能重装：重装会换掉 .venv，还会撞上 hiro data update 的锁（#230 复审）
		reBusy := s.booting || s.data.updating
		if !s.boot.Ready || reBusy {
			s.reinstallAsk = false
		}
		// 重装要先确认（用户 11-30 定：原来一点就开始重跑安装脚本，和旁边的普通按钮长得一样）
		if s.boot.Ready && !s.reinstallAsk && kit.Secondary(c, "重装运行环境…").Key("reinstall").Label("重装运行环境").AlignSelf(ui.Start).Disabled(reBusy).Clicked() && !reBusy {
			s.reinstallAsk = true
		}
		if s.reinstallAsk {
			kit.Callout(c, "reinstall-confirm", kit.CalloutWarn, "确认重装运行环境？",
				"会重跑安装脚本（装好的步骤跳过），要联网，几分钟内不能开局。\n游戏数据顺带检查更新，设置和对局记录不动；中途失败要联网重试。", false,
				kit.Act{Label: "确认重装", Do: func() {
					s.reinstallAsk = false
					if err := s.d.BootReset(); err == nil {
						s.boot.Ready = false
						s.installEnv(h)
					}
				}},
				kit.Act{Label: "取消", Do: func() { s.reinstallAsk = false }})
		}
	}
}

// needsKey：这个服务商要不要 Key（命令行类的 codex / claude 和「不使用模型」不要）。
// wizardTests：向导模型这一步点「下一步」要不要先测。向导里没有「测试连接」（N92），Codex / Claude CLI 不要 Key 也得在这里测
// 命令行能不能用（#649 审查）；只有不使用模型没什么可测。
func wizardTests(provider string) bool {
	return provider != "" && provider != "none"
}

func needsKey(provider string) bool {
	switch provider {
	case "", "none", "codex", "claude":
		return false
	}
	return true
}

// openInSection 是「启动默认页」：首页（页面，缺省）/ AI 助手（对话）。
func (s *S) openInSection(c *ui.Context) {
	st := s.d.Settings()
	i := 0
	if st.OpenIn == "chat" {
		i = 1
	}
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
		ui.Text(c, "启动默认页").FontSize(kit.FSmall).TextColor(kit.Ink2)
		c.Key("open-in")
		ui.Segmented(c, &i, "首页", "AI 助手")
	})
	want := ""
	if i == 1 {
		want = "chat"
	}
	if want != st.OpenIn {
		st.OpenIn = want
		_ = s.d.Save(st, "")
	}
}

// cardViewSection 是「卡片显示」：列表（缺省）/ 网格。
func (s *S) cardViewSection(c *ui.Context) {
	st := s.d.Settings()
	i := 0
	if st.LibraryGrid {
		i = 1
	}
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
		ui.Text(c, "卡片显示").FontSize(kit.FSmall).TextColor(kit.Ink2)
		c.Key("card-view")
		ui.Segmented(c, &i, "列表", "网格")
	})
	kit.Note(c, "用于资料库的偶像卡、支援卡、回忆，以及开局、编成方案页选偶像卡；网格可搜索、筛选、翻页。对话右侧面板里的资料库仍按列表显示。")
	if want := i == 1; want != st.LibraryGrid {
		st.LibraryGrid = want
		_ = s.d.Save(st, "")
	}
}

// userWaits 是「等你的时间」几档（值存 settings.json 的 user_wait，秒）。
var userWaits = [][2]string{{"30", "30 秒"}, {"60", "1 分钟"}, {"120", "2 分钟"}, {"180", "3 分钟"}, {"300", "5 分钟"}}

// liveChoices 是「培育结束后的 LIVE」几种（值存 settings.json 的 live，hiro.cli.play_prefs 变成 HIRO_LIVE / HIRO_PHOTO_PICK）。
var liveChoices = [][2]string{
	{"play", "播放 LIVE · 默认照片"},
	{"play_pick", "播放 LIVE · 手选照片"},
	{"watch", "手动观看（开始前暂停）"},
	{"pick", "跳过 LIVE · 手选照片"},
	{"auto", "跳过 LIVE · 默认照片"},
}

// produceSection 是「培育」：LIVE 和回忆照片、未读剧情、没过线重打、H.I.F 的攻略包和选拔搜索（11-27：原来只写在启动脚本的环境变量里，界面上找不到）。
// 改了只影响之后开的局。
func (s *S) produceSection(c *ui.Context) {
	st := s.d.Settings()
	changed := false

	// 等待时间（11-28 用户）：未读剧情、选回忆照片、亲自看 LIVE、再挑战前交给你，统一一个时间
	kit.Section(c, "等待时间")
	wi := 1
	for i, w := range userWaits {
		if w[0] == st.UserWait {
			wi = i
		}
	}
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Key("user-wait").Children(func() {
		ui.Text(c, "最长等待").FontSize(kit.FSmall).TextColor(kit.Ink2)
		ui.Segmented(c, &wi, userWaits[0][1], userWaits[1][1], userWaits[2][1], userWaits[3][1], userWaits[4][1])
	})
	kit.Note(c, "未读剧情、选照片、手动观看 LIVE、再挑战前接管共用此时长；超时按默认处理（剧情 / LIVE 关闭游戏，照片用默认）。时间过长游戏可能报通信错误。")
	if want := userWaits[wi][0]; want != st.UserWait && !(st.UserWait == "" && want == "60") {
		st.UserWait, changed = want, true
	}
	wait := userWaits[wi][1]

	kit.Section(c, "培育结束后的 LIVE")
	live := st.Live
	if live == "" {
		live = "play"
	}
	ui.Column(c).Key("live-group").Children(func() {
		ui.RadioGroup(c, func() {
			for _, ch := range liveChoices {
				ui.Row(c).Key("live-" + ch[0]).Children(func() { ui.Radio(c, &live, ch[0], ch[1]) })
			}
		}).Label("培育结束后的 LIVE")
	}).Tooltip("需要等待时会发送通知并将 DMM 窗口居中；手动观看 " + wait + "无操作自动关闭游戏，选照片 " + wait + "无操作则采用默认。")
	kit.Note(c, "需要手动操作时会发出通知；超时无操作将按默认处理或关闭游戏。")
	if live != st.Live && !(st.Live == "" && live == "play") {
		st.Live, changed = live, true
	}

	kit.Section(c, "未读剧情")
	unread := 0
	if st.UnreadStory == "stop" {
		unread = 1
	}
	ui.Row(c).Key("unread-story").Children(func() { ui.Segmented(c, &unread, "自动跳过", "暂停等待") })
	kit.Note(c, "暂停时会发出通知，看完后自动继续（"+wait+"无操作自动退出）。")
	if want := []string{"skip", "stop"}[unread]; want != st.UnreadStory && !(st.UnreadStory == "" && want == "skip") {
		st.UnreadStory, changed = want, true
	}

	kit.Section(c, "考试未达标")
	retry := 3
	if n, err := strconv.Atoi(st.RetryMax); err == nil && n >= 0 && n <= 3 {
		retry = n
	}
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Key("retry-max").Children(func() {
		ui.Text(c, "最多再挑战").FontSize(kit.FSmall).TextColor(kit.Ink2)
		ui.Segmented(c, &retry, "0 次", "1 次", "2 次", "3 次")
	})
	if want := strconv.Itoa(retry); want != st.RetryMax && !(st.RetryMax == "" && retry == 3) {
		st.RetryMax, changed = want, true
	}
	handoff := st.RetryHandoff
	ui.Row(c).Key("retry-handoff").Children(func() {
		ui.Checkbox(c, &handoff, "再挑战前等待 "+wait+"供手动接管")
	})
	if handoff != st.RetryHandoff {
		st.RetryHandoff, changed = handoff, true
	}
	kit.Note(c, "仅使用免费次数与再挑战券，绝不消耗钻石。")

	kit.Section(c, "H.I.F")
	guides := st.HifGuides
	ui.Row(c).Key("hif-guides").Children(func() {
		ui.Checkbox(c, &guides, "启用全偶像攻略包（按对应流派策略选卡）")
	})
	probe := st.ExamScheduleProbe
	ui.Row(c).Key("exam-probe").Children(func() { ui.Checkbox(c, &probe, "考试首回合读取审查日程（获取三项倍率）") })
	kit.Note(c, "各场次快速 / 搜索出牌请在「开局」页配置；使用搜索模式建议开启审查日程。")
	if guides != st.HifGuides || probe != st.ExamScheduleProbe {
		st.HifGuides, st.ExamScheduleProbe, changed = guides, probe, true
	}

	s.examEngineSection(c, &st, &changed)
	s.gkmsSection(c, &st, &changed)

	kit.Section(c, "编成位")
	reserved := !st.FormationAnySlot
	ui.Row(c).Key("formation-reserved").Children(func() {
		ui.Checkbox(c, &reserved, formationReservedLabel)
	}).Tooltip("开局要写编成时，支援卡与回忆都写进 18–20 号编成，直接替换其中原有的卡，不再另行确认。")
	kit.Note(c, "18–20 号留给初星助手。关闭后改为挑选空位，编成都满时暂停并询问。")
	if reserved == st.FormationAnySlot {
		st.FormationAnySlot, changed = !reserved, true
	}

	kit.Section(c, "编成时找卡")
	filterIdol, filterSupport := st.CardSearchFilterIdol, st.CardSearchFilterSupport
	ui.Row(c).Key("card-search-filter-idol").Children(func() {
		ui.Checkbox(c, &filterIdol, "选偶像前先按头像筛选")
	})
	ui.Row(c).Key("card-search-filter-support").Children(func() {
		ui.Checkbox(c, &filterSupport, "找支援卡前先按类型筛选（仅自有卡）")
	})
	kit.Note(c, "实验功能，尚未实机验证。认不出筛选界面时照常逐页查找；游戏可能会记住筛选，关闭后如找不到卡请在游戏里清除筛选。")
	if filterIdol != st.CardSearchFilterIdol || filterSupport != st.CardSearchFilterSupport {
		st.CardSearchFilterIdol, st.CardSearchFilterSupport, changed = filterIdol, filterSupport, true
	}
	if changed {
		_ = s.d.Save(st, "")
	}
}
