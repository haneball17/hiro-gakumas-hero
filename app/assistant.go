package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strings"
	"time"

	agentdocs "github.com/matto49/hiro-gakumas-hero/app/agent"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/shell"
	"github.com/matto49/hiro-gakumas-hero/app/usagelog"
)

// 模型配置和对话入口（设计稿 §8）：照 magpie 的「服务商 + Key + 模型」。
//
//	API 服务商（Presets：DeepSeek、Kimi、通义千问、智谱 GLM、OpenAI、OpenRouter、自定义）
//	          都走 OpenAI 兼容接口：填 API Key（按服务商分别存进数据目录的 model-keys.json，0600；界面只显示「已保存」）→ /models 列模型 → 选一个；
//	          右侧对话走内置的工具调用循环（Agent），对局里规则拿不准时的决策也用它（HIRO_LLM=openai:…）
//	codex     用户已登录的 codex 命令行，当外部 agent 跑：读 hiro 的说明、自己调 hiro 命令（设置页「高级」里）
//	claude    用户已登录的 claude 命令行，同上
//
// 命令行模式只读：它们只能查信息；要开局时在回答里写 HIRO_ACTION 行，由程序发起、拿到待确认后出确认卡。
// hiro 命令行在 HIRO_AGENT_SANDBOX 下另外拒绝 confirm / secret / run start。

// Preset 是一家 OpenAI 兼容的 API 服务商。名称在界面的消息目录里（providerXxx），这里只放地址。
type Preset struct {
	ID           string `json:"id"`
	BaseURL      string `json:"base_url"`      // 自定义为空，要用户填
	DefaultModel string `json:"default_model"` // 只有 DeepSeek 有缺省模型；其他家从 /models 里选
	KeyURL       string `json:"key_url"`       // 去哪里创建 Key（设置页提示用）
}

// Presets 是设置页可选的 API 服务商（顺序即界面顺序）。
var Presets = []Preset{
	{ID: "deepseek", BaseURL: DefaultDeepSeekURL, DefaultModel: DefaultDeepSeekModel, KeyURL: "https://platform.deepseek.com/api_keys"},
	{ID: "kimi", BaseURL: "https://api.moonshot.cn/v1", KeyURL: "https://platform.moonshot.cn/console/api-keys"},
	{ID: "qwen", BaseURL: "https://dashscope.aliyuncs.com/compatible-mode/v1", KeyURL: "https://bailian.console.aliyun.com/?apiKey=1"},
	{ID: "glm", BaseURL: "https://open.bigmodel.cn/api/paas/v4", KeyURL: "https://open.bigmodel.cn/usercenter/apikeys"},
	{ID: "openai", BaseURL: "https://api.openai.com/v1", KeyURL: "https://platform.openai.com/api-keys"},
	{ID: "openrouter", BaseURL: "https://openrouter.ai/api/v1", KeyURL: "https://openrouter.ai/settings/keys"},
	{ID: "custom"},
}

func preset(id string) (Preset, bool) {
	for _, p := range Presets {
		if p.ID == id {
			return p, true
		}
	}
	return Preset{}, false
}

// isAPI 是走 API Key 的服务商（不是命令行、不是「不用模型」）。
func isAPI(id string) bool {
	_, ok := preset(id)
	return ok
}

// keyName 是这家服务商的 Key 在 model-keys.json 里的名字。
func keyName(id string) string { return id + "-api-key" }

// Settings 是模型设置（不含 Key）。
type Settings struct {
	StationEnabled *bool  `json:"station_enabled,omitempty"`
	StationSubject string `json:"station_subject,omitempty"`

	Provider string `json:"provider"`           // Presets 里的一家（缺省 deepseek）/ codex / claude / none（不用模型）
	Model    string `json:"model,omitempty"`    // 用哪个模型
	BaseURL  string `json:"base_url,omitempty"` // 自定义服务商的地址；预设的服务商留空用预设地址
	HasKey   bool   `json:"has_key"`            // 当前服务商有没有存 Key
	// HasKeys：每家服务商有没有存 Key（切换服务商时界面显示「已保存」用）。只在给界面的结果里有，不写进文件。
	HasKeys map[string]bool `json:"has_keys,omitempty"`
	// WizardDone：新手向导走完了（或跳过了），之后打开直接进主窗口。
	WizardDone bool `json:"wizard_done,omitempty"`
	// WizardStep：向导走到第几步（0 起）。重开程序（比如以管理员身份重新打开）从这一步接着走，不从头来（G3）
	WizardStep int `json:"wizard_step,omitempty"`
	// Permission：操作权限档（ask / read / readwrite / all，空 = read）；AllowAllConfirmed：第一次切到 all 时确认过（只弹一次）。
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
	// CloseGameAfter：任务正常完成后自动关游戏（侧栏底部的开关，11-25 用户：要一个所有任务通用、随手开关的）
	CloseGameAfter bool `json:"close_game_after,omitempty"`
	// CloseSelfAfter：任务做完后连初星助手自己也关掉（侧栏底部，11-26 用户：这个用得很多）
	CloseSelfAfter bool `json:"close_self_after,omitempty"`
	// OpenIn：打开时进哪种界面："chat" = 问 AI，其余 = 页面（首页，缺省；11-26 用户定）
	OpenIn string `json:"open_in,omitempty"`
	// LibraryGrid：资料库和偶像卡选择器按网格显示（同 app/plugins/settings.Settings，缺省列表）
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
	// ExamEngineGakumas / ExamEngineSeedlock：独立考试引擎及其「种子还原」子开关（缺省都关；同 app/plugins/settings.Settings，两处结构要一致）
	ExamEngineGakumas  bool `json:"exam_engine_gakumas,omitempty"`
	ExamEngineSeedlock bool `json:"exam_engine_seedlock,omitempty"`
	// GkmsOff：关掉随包的 GKMS 育成插件（缺省开；同 app/plugins/settings.Settings）
	GkmsOff bool `json:"gkms_off,omitempty"`
	// FormationAnySlot：关掉了「开局用固定编成位 18–20」（11-29 用户定缺省开；hiro.brain.formation_plan.reserved_on 读）
	FormationAnySlot bool `json:"formation_any_slot,omitempty"`
	// CardSearchFilterIdol / CardSearchFilterSupport：编成找卡前先用游戏内筛选（缺省都关；同 app/plugins/settings.Settings，两处结构要一致）
	CardSearchFilterIdol    bool `json:"card_search_filter_idol,omitempty"`
	CardSearchFilterSupport bool `json:"card_search_filter_support,omitempty"`
	// 存储空间（11-28 设置「存储空间」页；hiro.cli.storage 读）：Shots / DailyShots：""（= off，缺省不保存）/ 7d / all；
	// ErrorShotsOff：截图不保存时出错也不留画面；LogDays：""（= 30）/ 7 / 0（不删）；StorageCap（自动清理上限）：""（= 2 GB）/ 1 / 5 / 10 / 20 / 0（不自动清理）
	Shots         string `json:"shots,omitempty"`
	DailyShots    string `json:"daily_shots,omitempty"`
	ErrorShotsOff bool   `json:"error_shots_off,omitempty"`
	LogDays       string `json:"log_days,omitempty"`
	StorageCap    string `json:"storage_cap,omitempty"`
	// BetaUpdates：「检查更新」也看测试版（设置插件的同名字段，update.go）；两边字段要对上，convert 经 JSON 往返
	BetaUpdates bool `json:"beta_updates,omitempty"`
	// DmmGameDir：Windows DMM 版游戏目录，供启动引导、组件事务管理与回滚使用。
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
		return "", fmt.Errorf("不支持的 DMM 语言模式 %q（仅支持 ja 或 zh-CN）", v)
	}
}

// DefaultDeepSeek 是 DeepSeek 的缺省地址和模型。
const (
	DefaultDeepSeekURL   = "https://api.deepseek.com"
	DefaultDeepSeekModel = "deepseek-flash" // 2026-11-17 /models 只列 deepseek-flash、deepseek-v4-pro
)

var errNoKey = errors.New("没有保存 Key")

// legacyDeepSeek：没填或旧名字。deepseek-chat / deepseek-reasoner 现在都由 deepseek-flash 应答，统一写成 flash。
var legacyDeepSeek = map[string]bool{"": true, "deepseek-chat": true, "deepseek-reasoner": true}

// endpoint 是这家服务商实际用的地址：自定义用填的，预设的用预设地址（旧设置里 DeepSeek 填过的地址照用）。
func endpoint(id, baseURL string) string {
	p, _ := preset(id)
	if id == "custom" || (baseURL != "" && id == "deepseek") {
		return strings.TrimRight(strings.TrimSpace(baseURL), "/")
	}
	return p.BaseURL
}

// Models 列出这家服务商这个 Key 能用的模型（GET /models），设置页的下拉框用。
// key 为空时用已存的；baseURL 只对自定义服务商有用。
func (a *Assistant) Models(ctx context.Context, provider, baseURL, key string) ([]string, error) {
	if !isAPI(provider) {
		return nil, errors.New("这家不用 API Key")
	}
	if key = strings.TrimSpace(key); key == "" {
		k, err := a.Keys.Get(keyName(provider))
		if err != nil || k == "" {
			return nil, errors.New("未填写 API Key")
		}
		key = k
	}
	url := endpoint(provider, baseURL)
	if url == "" {
		return nil, errors.New("未填写接口地址")
	}
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, "GET", url+"/models", nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+key)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return nil, fmt.Errorf("无法连接服务商：%w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode == 401 || resp.StatusCode == 403 {
		return nil, ErrUnauthorized
	}
	if resp.StatusCode >= 300 {
		return nil, fmt.Errorf("服务商返回异常（HTTP %d）", resp.StatusCode)
	}
	var out struct {
		Data []struct {
			ID string `json:"id"`
		} `json:"data"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&out); err != nil {
		return nil, errors.New("模型列表解析失败")
	}
	ids := []string{}
	for _, m := range out.Data {
		if m.ID != "" {
			ids = append(ids, m.ID)
		}
	}
	sort.Strings(ids)
	return ids, nil
}

// Providers 是设置页的服务商列表（预设地址、缺省模型、创建 Key 的地址）。
func (a *Assistant) Providers() []Preset { return Presets }

// KeyStore 存模型的 API Key。
type KeyStore interface {
	Get(name string) (string, error)
	Set(name, value string) error
	Delete(name string) error
}

// Assistant 是界面用的对话入口（绑定给网页）。
type Assistant struct {
	Home string   `json:"-"`
	Keys KeyStore `json:"-"`
	Hiro *Hiro    `json:"-"`
	// ExtTools 是外部插件给内置 agent 的工具（命令行 agent 用不了）。
	ExtTools func() []ExtTool `json:"-"`
}

func (a *Assistant) settingsPath() string { return filepath.Join(a.Home, "settings.json") }

// Settings 读模型设置。
func (a *Assistant) Settings() Settings {
	var s Settings
	if b, err := os.ReadFile(a.settingsPath()); err == nil {
		_ = json.Unmarshal(b, &s)
	}
	if s.Provider == "" {
		s.Provider = "deepseek" // 缺省用 DeepSeek
	}
	if s.Provider == "deepseek" && legacyDeepSeek[s.Model] {
		s.Model = DefaultDeepSeekModel
	}
	s.HasKeys = map[string]bool{}
	for _, p := range Presets {
		if k, err := a.Keys.Get(keyName(p.ID)); err == nil && k != "" {
			s.HasKeys[p.ID] = true
		}
	}
	s.HasKey = s.HasKeys[s.Provider]
	return s
}

// apiConfig 是当前 API 服务商的地址、模型和 Key；没配好返回说明。
func (a *Assistant) apiConfig() (url, model, key string, err error) {
	s := a.Settings()
	if !isAPI(s.Provider) {
		return "", "", "", errors.New("尚未配置模型：请前往「设置 → AI 模型」选择服务商")
	}
	key, kerr := a.Keys.Get(keyName(s.Provider))
	if kerr != nil || key == "" {
		return "", "", "", errors.New("未填写 API Key：请前往「设置 → AI 模型」填写")
	}
	url, model = endpoint(s.Provider, s.BaseURL), s.Model
	if p, _ := preset(s.Provider); model == "" {
		model = p.DefaultModel
	}
	switch {
	case url == "":
		return "", "", "", errors.New("未填写接口地址：请前往「设置 → AI 模型」填写")
	case model == "":
		return "", "", "", errors.New("未选择模型：请前往「设置 → AI 模型」选择")
	}
	return url, model, key, nil
}

// jobEnv 是开局时交给工具层的模型设置（对局里的 LLM 跟着这里走，hiro.brain.llm 读这些变量）：
// API 服务商配好了 → OpenAI 兼容接口；Claude / Codex → 本机命令行；不用模型或没配好 → off（只用规则和算法）。
func (a *Assistant) jobEnv() []string {
	s := a.Settings()
	var env []string
	if s.ProduceAIOff { // 关了「育成兜底」：育成里只用规则和算法（设计 2026-12-04）
		env = []string{"HIRO_LLM=off"}
	} else {
		switch s.Provider {
		case "claude":
			env = []string{"HIRO_LLM=claude:sonnet"}
		case "codex":
			env = []string{"HIRO_LLM=codex"}
		default:
			if url, model, key, err := a.apiConfig(); err == nil {
				env = []string{"HIRO_LLM=openai:" + model, "OPENAI_BASE_URL=" + url, "OPENAI_API_KEY=" + key}
			} else {
				env = []string{"HIRO_LLM=off"}
			}
		}
	}
	// 显式环境变量 HIRO_DMM_LOCALE 优先于桌面设置；缺省 ja 时不额外附加，保持与 llm_env_cases.json 一致。
	// 若 env 或 settings 中写了非法值，原样透传给下层校验拒绝，不静默降级为 ja。
	if envLoc := strings.TrimSpace(os.Getenv("HIRO_DMM_LOCALE")); envLoc != "" {
		env = append(env, "HIRO_DMM_LOCALE="+envLoc)
	} else if sLoc := strings.TrimSpace(s.DmmLocale); sLoc != "" && sLoc != "ja" {
		env = append(env, "HIRO_DMM_LOCALE="+sLoc)
	}
	return env
}

// Save 保存模型设置；key 非空时存进这家服务商的 Key（model-keys.json；空的不动已存的）。
func (a *Assistant) Save(s Settings, key string) error {
	if s.Provider != "" && !isAPI(s.Provider) && s.Provider != "codex" && s.Provider != "claude" && s.Provider != "none" {
		return fmt.Errorf("不认识的服务商 %q", s.Provider)
	}
	if s.DmmLocale != "" {
		normLoc, err := NormalizeDmmLocale(s.DmmLocale)
		if err != nil {
			return err
		}
		s.DmmLocale = normLoc
	}
	if s.Provider == "" {
		s.Provider = "deepseek"
	}
	if k := strings.TrimSpace(key); k != "" {
		if !isAPI(s.Provider) {
			return errors.New("这家不用 API Key")
		}
		if err := a.Keys.Set(keyName(s.Provider), k); err != nil {
			return fmt.Errorf("Key 存不进本机文件：%w", err)
		}
	}
	if s.Provider != "custom" && s.Provider != "deepseek" {
		s.BaseURL = "" // 预设地址不写进文件：以后预设改了跟着改
	}
	// has_key 只记「有没有」（给 hiro doctor 看），Key 本身只在 model-keys.json 里
	s.HasKey = false
	if isAPI(s.Provider) {
		k, err := a.Keys.Get(keyName(s.Provider))
		s.HasKey = err == nil && k != ""
	}
	s.HasKeys = nil
	// 换了模型设置：「不收图」记录可能是误判或已过时，清掉让下次重新试一次附图（终审 I3）
	_ = os.Remove(filepath.Join(a.Home, "agent", "no-image-models.json"))
	b, _ := json.MarshalIndent(s, "", "  ")
	if err := os.MkdirAll(a.Home, 0o755); err != nil {
		return err
	}
	return os.WriteFile(a.settingsPath(), b, 0o600)
}

func (a *Assistant) provider() (ChatProvider, error) {
	url, model, key, err := a.apiConfig()
	if err != nil {
		return nil, err
	}
	return OpenAICompat{BaseURL: url, Model: model, Key: key, Client: &http.Client{Timeout: 120 * time.Second},
		Home: a.Home, Provider: a.Settings().Provider}, nil
}

// TestResult 是「测试」按钮的结果。
type TestResult struct {
	OK      bool   `json:"ok"`
	Message string `json:"message"`
}

// Test 试一下当前的模型配置能不能用（不调工具）。
func (a *Assistant) Test(ctx context.Context) TestResult {
	s := a.Settings()
	switch s.Provider {
	case "codex", "claude":
		bin, err := exec.LookPath(s.Provider)
		if err != nil {
			return TestResult{Message: fmt.Sprintf("找不到 %s 命令：先装好并登录", s.Provider)}
		}
		return TestResult{OK: true, Message: "找到了 " + bin}
	}
	p, err := a.provider()
	if err != nil {
		return TestResult{Message: err.Error()}
	}
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	m, err := p.Chat(ctx, []chatMessage{{Role: "user", Content: "只回答两个字：可以"}}, nil)
	if err != nil {
		return TestResult{Message: err.Error()}
	}
	return TestResult{OK: true, Message: "模型回答：" + strings.TrimSpace(m.Content)}
}

// Ask 让初星助手回答一句话（history 是之前的对话）。
func (a *Assistant) Ask(ctx context.Context, history []Turn, text string) (Reply, error) {
	return a.AskWith(ctx, history, text, "", nil)
}

// imagesOff：设置里关了「出错分析附截图」。
func (a *Assistant) imagesOff() bool { return a.Settings().ErrorShotsToModelOff }

// ErrAssistantOff：玩家在设置里关掉了「通用助手」（设计 2026-12-04「两种模式」）。
var ErrAssistantOff error = &plugin.UserError{Message: "通用助手已关闭", Hint: "要用 AI 对话和出错分析，请前往「设置 → AI 模型」打开「通用助手」。", Actions: []string{plugin.ActionSettings}}

// AskWith 同 Ask，另带这一轮的上下文 extra 和工具进度回调 onTool（原生界面用）。
func (a *Assistant) AskWith(ctx context.Context, history []Turn, text, extra string, onTool func(name, summary string)) (Reply, error) {
	s := a.Settings()
	if s.AssistantOff { // 设计 2026-12-04：关掉「通用助手」时对话不调模型
		return Reply{}, ErrAssistantOff
	}
	switch s.Provider {
	case "codex", "claude":
		bin, err := exec.LookPath(s.Provider)
		if err != nil {
			return Reply{}, fmt.Errorf("未找到 %s 命令：请先安装并登录，或前往「设置 → AI 模型」切换服务商", s.Provider)
		}
		return CLIAgent{Kind: s.Provider, Bin: bin, Hiro: a.Hiro, Home: a.Home, Extra: extra, ImagesOff: s.ErrorShotsToModelOff}.Ask(ctx, history, text)
	}
	p, err := a.provider()
	if err != nil {
		return Reply{}, err
	}
	tools, err := LoadTools(ctx, a.Hiro)
	if err != nil {
		return Reply{}, fmt.Errorf("运行环境不可用：%w", err)
	}
	var ext []ExtTool
	if a.ExtTools != nil {
		ext = a.ExtTools()
	}
	if plugin.DiagnosisOnly(ctx) { // 没人在场的出错自动分析：只给查询类工具，外部插件的工具也不给（终审 2 M3）
		tools, ext = diagnosisTools(tools), nil
	}
	return (&Agent{Hiro: a.Hiro, Tools: tools, Provider: p, Extra: extra, OnTool: onTool, Ext: ext, Home: a.Home, ImagesOff: a.imagesOff()}).Ask(ctx, history, text)
}

// diagnosisPrefixes 是出错自动分析能用的查询命令（按命令名前缀）；要动游戏的（act）另外放行，它们只出确认卡、等玩家点。
var diagnosisPrefixes = []string{"job ", "doctor", "settings show", "skill ", "info ", "plan show", "run status", "run events", "run report", "pending list"}

// diagnosisTools 从全部工具里挑出自动分析能用的：查询命令白名单 + act（确认卡）。
// 注册成 read、却有副作用的（run stop / pause / resume / takeover、secret copy、plan set-slots、catalog sync 等）都不给。
func diagnosisTools(all []ToolSpec) []ToolSpec {
	var out []ToolSpec
	for _, t := range all {
		ok := t.Risk == "act"
		for _, p := range diagnosisPrefixes {
			if t.Name == strings.TrimSpace(p) || strings.HasPrefix(t.Name, p) {
				ok = true
			}
		}
		if ok {
			out = append(out, t)
		}
	}
	return out
}

// ---------------------------------------------------------------------------- 命令行 agent

// CLIAgent 用用户已登录的 claude / codex 命令行当 agent：它们按说明自己调 hiro 命令。
type CLIAgent struct {
	// Extra 是这一轮的「现在的情况」（各插件的上下文）。
	Extra string
	Kind  string // claude / codex
	Bin   string
	Hiro  *Hiro
	Home  string
	// ImagesOff：设置里关了「出错分析附截图」，提示里让它别去打开画面文件（终审 I2）
	ImagesOff bool
}

const cliRules = `

工具：在终端里运行只读的 hiro 命令查信息，例如 hiro info summary、hiro info supports --rarity SSR、hiro catalog search 好調、hiro run status、hiro tools。每条命令打印一行 JSON。
你不能开局、扫描、确认或碰账号密码：hiro run start、hiro confirm、hiro secret … 都会被拒绝。
要开局或扫描时，在回答最后单独写一行：
HIRO_ACTION: run start <种类> [参数]
例如 HIRO_ACTION: run start daily、HIRO_ACTION: run start hif --command new --mode qualify、HIRO_ACTION: run start tower --idol 篠澤広 --layers 1。
程序会替你发起，并给玩家一张确认卡，玩家点了才开始。一次回答最多写一行。
有几张偶像卡都合适、要玩家挑一张时，不要写文字列表让玩家打字，在回答最后单独写一行：
HIRO_CHOICE: idols <偶像卡编号> <偶像卡编号> …
界面会给玩家一张能点的选择卡，玩家点了会回你一句。写了 HIRO_CHOICE 就不要再写 HIRO_ACTION。只回答玩家，不要改任何文件。`

// cliAllowed 是命令行 agent 能跑的只读命令（Claude 的权限白名单）；cliDenied 明确拒绝（压过用户自己设置里更宽的规则）。
var (
	cliAllowed = []string{"Bash(hiro info:*)", "Bash(hiro catalog:*)", "Bash(hiro run status:*)", "Bash(hiro run events:*)",
		"Bash(hiro pending list:*)", "Bash(hiro tools:*)", "Bash(hiro doctor)", "Bash(hiro usage:*)",
		// 设计 2026-12-04「查询工具」：任务详情 / 画面、自检、设置（密钥打码）、skill
		"Bash(hiro job:*)", "Bash(hiro doctor:*)", "Bash(hiro settings show)", "Bash(hiro skill:*)", "Bash(hiro report bundle:*)"}
	cliDenied = []string{"Bash(hiro confirm:*)", "Bash(hiro cancel:*)", "Bash(hiro secret:*)", "Bash(hiro run start:*)",
		"Bash(hiro run stop:*)", "Bash(hiro run pause:*)", "Bash(hiro run resume:*)", "Bash(hiro run takeover:*)", "Bash(pbpaste:*)"}
)

// actionLine 是 agent 请求开局的那一行。
var actionLine = regexp.MustCompile(`(?m)^\s*HIRO_ACTION:\s*(.+?)\s*$`)

// choiceLine 是 agent 请玩家挑偶像卡的那一行（HIRO_CHOICE: idols <编号> …）。
var choiceLine = regexp.MustCompile(`(?m)^\s*HIRO_CHOICE:\s*idols\s+(.+?)\s*$`)

// choiceCards 把回答里的 HIRO_CHOICE 行做成选择卡，并从回答里去掉这一行。
func choiceCards(reply string) ([]map[string]any, string) {
	var cards []map[string]any
	if m := choiceLine.FindStringSubmatch(reply); m != nil {
		ids := strings.Fields(m[1])
		if len(ids) > 8 {
			ids = ids[:8]
		}
		opts := make([]any, 0, len(ids))
		for _, id := range ids {
			opts = append(opts, map[string]any{"id": id})
		}
		if len(opts) > 0 {
			cards = append(cards, map[string]any{"type": "choice", "kind": "idols", "options": opts, "status": "waiting"})
		}
	}
	return cards, strings.TrimSpace(choiceLine.ReplaceAllString(reply, ""))
}

func (c CLIAgent) prompt(history []Turn, text string) string {
	var b strings.Builder
	if len(history) > 0 {
		b.WriteString("之前的对话：\n")
		for _, h := range history {
			who := "玩家"
			if h.Role == "assistant" {
				who = "初星助手"
			}
			b.WriteString(who + "：" + h.Content + "\n")
		}
		b.WriteString("\n")
	}
	b.WriteString("玩家这次说：" + text)
	return b.String()
}

// shim 在 HIRO_HOME/bin 放一个 hiro 命令，指向程序自己的工具层。
func (c CLIAgent) shim() (string, error) {
	dir := filepath.Join(c.Home, "bin")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return "", err
	}
	cmd := c.Hiro.command()
	if runtime.GOOS == "windows" {
		var parts []string
		for _, s := range cmd {
			parts = append(parts, `"`+s+`"`)
		}
		return dir, os.WriteFile(filepath.Join(dir, "hiro.cmd"), []byte("@echo off\r\n"+strings.Join(parts, " ")+" %*\r\n"), 0o755)
	}
	var parts []string
	for _, s := range cmd {
		parts = append(parts, "'"+strings.ReplaceAll(s, "'", `'\''`)+"'")
	}
	return dir, os.WriteFile(filepath.Join(dir, "hiro"), []byte("#!/bin/sh\nexec "+strings.Join(parts, " ")+` "$@"`+"\n"), 0o755)
}

// system 是命令行 agent 的系统提示：通用说明 + AGENTS.md 和 skill 目录 + 命令行用法 + 文件在哪（设计 2026-12-04）。
func (c CLIAgent) system() string {
	skills := filepath.Join(c.Home, "agent", "skills")
	return SystemPrompt + "\n\n" + agentdocs.Prompt() + cliRules + "\n\n命令行里的对应：job_list / job_show / job_frame = hiro job list / show / frame，" +
		"doctor = hiro doctor，settings_show = hiro settings show，skill_list / skill_read = hiro skill list / read；" +
		"skill 全文也可以直接读 " + skills + "/<名字>/SKILL.md。" + c.frameRule()
}

func (c CLIAgent) frameRule() string {
	if c.ImagesOff {
		return "玩家在设置里关了「出错分析附截图」：不要打开 hiro job frame 写出的画面文件，只看 job show 里的事件和判页结果。"
	}
	return "hiro job frame 返回的 path 是一张图片，直接打开看出错时的游戏画面。"
}

// argv 是命令行 agent 的参数：Claude 只给只读命令白名单、不读用户自己的设置；Codex 用只读沙箱（不能写文件、不能联网）。
func (c CLIAgent) argv(prompt, lastFile string) []string {
	sys := c.system()
	if c.Kind == "codex" {
		return []string{c.Bin, "exec", "--skip-git-repo-check", "-s", "read-only", "-C", c.Home, "--output-last-message", lastFile,
			sys + "\n\n" + prompt}
	}
	argv := []string{c.Bin, "-p", prompt, "--append-system-prompt", sys,
		"--permission-mode", "default", "--setting-sources", "project", "--output-format", "json"}
	argv = append(argv, "--allowedTools")
	argv = append(argv, cliAllowed...)
	// 画面文件和 agent 说明都在 HIRO_HOME 下，Claude 的工作目录就是它，读文件本来就放行，不另加 Read 规则（终审 M3：Windows 上路径写法也不对）
	argv = append(argv, "--disallowedTools")
	return append(argv, cliDenied...)
}

// status 把当前任务写成一句话放进提示词（Codex 的只读沙箱连不上本机服务）。
func (c CLIAgent) status(ctx context.Context) string {
	r := c.Hiro.Call(ctx, []string{"run", "status"})
	var d struct {
		Current *struct {
			Summary string `json:"summary"`
			State   string `json:"state"`
		} `json:"current"`
	}
	if !r.OK || json.Unmarshal(r.Data, &d) != nil {
		return ""
	}
	if d.Current == nil {
		return "（现在没有在跑的任务）\n"
	}
	return "（现在在跑：" + d.Current.Summary + "，状态 " + d.Current.State + "）\n"
}

// fullPrompt 是交给命令行 agent 的整段话：这一轮的上下文（没有时退回只写当前任务）+ 对话。
func (c CLIAgent) fullPrompt(ctx context.Context, history []Turn, text string) string {
	if strings.TrimSpace(c.Extra) != "" {
		return c.Extra + "\n\n" + c.prompt(history, text)
	}
	return c.status(ctx) + c.prompt(history, text)
}

func (c CLIAgent) Ask(ctx context.Context, history []Turn, text string) (Reply, error) {
	bin, err := c.shim()
	if err != nil {
		return Reply{}, err
	}
	prompt := c.fullPrompt(ctx, history, text)
	ctx, cancel := context.WithTimeout(ctx, 10*time.Minute)
	defer cancel()
	// 每一轮用自己的回答文件：出错自动分析和玩家的对话可能同时问 Codex（CodeRabbit #375）
	f, err := os.CreateTemp(c.Home, "codex-last-*.txt")
	if err != nil {
		return Reply{}, err
	}
	lastFile := f.Name()
	_ = f.Close()
	defer os.Remove(lastFile)
	argv := c.argv(prompt, lastFile)
	cmd := exec.CommandContext(ctx, argv[0], argv[1:]...)
	cmd.Dir = c.Home
	// HIRO_AGENT_SANDBOX：hiro 命令行在这个环境变量下拒绝开局、确认和账号密码（第二道拦截）
	cmd.Env = append(os.Environ(), "PATH="+bin+string(os.PathListSeparator)+os.Getenv("PATH"), "PYTHONUTF8=1", "HIRO_AGENT_SANDBOX=1")
	hideWindow(cmd)
	out, err := cmd.Output()
	res, parsed := parseClaudeJSON(c.Kind, out)
	c.record(ctx, res, parsed, err == nil && !res.IsError)
	if parsed && res.IsError {
		return Reply{}, fmt.Errorf("%s 出错：%s", c.Kind, strings.TrimSpace(res.Result))
	}
	if err != nil {
		var ee *exec.ExitError
		if errors.As(err, &ee) && len(ee.Stderr) > 0 {
			msg := strings.TrimSpace(string(ee.Stderr))
			if len(msg) > 400 {
				msg = msg[len(msg)-400:]
			}
			return Reply{}, fmt.Errorf("%s 出错：%s", c.Kind, msg)
		}
		return Reply{}, fmt.Errorf("%s 出错：%w", c.Kind, err)
	}
	reply := strings.TrimSpace(string(out))
	if parsed {
		reply = strings.TrimSpace(res.Result)
	}
	if c.Kind == "codex" {
		// 文件是先建好的：codex 没写（出错退出等）时是空的，这时保留标准输出
		if b, err := os.ReadFile(lastFile); err == nil && strings.TrimSpace(string(b)) != "" {
			reply = strings.TrimSpace(string(b))
		}
	}
	// 回答里的 HIRO_CHOICE 行：做成选择卡（玩家挑偶像卡）；有它就不再发起开局
	cards, reply := choiceCards(reply)
	// 回答里的 HIRO_ACTION 行：只认 run start，由程序自己发起（拿到的是待确认），做成确认卡；行本身从回答里去掉
	for _, m := range actionLine.FindAllStringSubmatch(reply, 2) {
		if len(cards) > 0 {
			break
		}
		args := strings.Fields(m[1])
		if len(args) < 3 || args[0] != "run" || args[1] != "start" {
			continue
		}
		r := c.Hiro.Call(ctx, args)
		switch {
		case r.Pending != nil:
			cards = append(cards, map[string]any{"type": "confirm", "pending": r.Pending.Map(), "status": "waiting"})
		case !r.OK && r.Error != nil:
			if card, ok := shell.AskCard(r.Error); ok { // N278：要问升不升级支援卡：出问卡
				cards = append(cards, card)
			} else {
				cards = append(cards, map[string]any{"type": "error", "error": r.Error})
			}
		}
	}
	reply = strings.TrimSpace(actionLine.ReplaceAllString(reply, ""))
	return Reply{Text: reply, Cards: cards}, nil
}

// claudeResult 是 claude -p --output-format json 的结果（只取用得到的字段）。
type claudeResult struct {
	Result  string   `json:"result"`
	IsError bool     `json:"is_error"`
	Cost    *float64 `json:"total_cost_usd"`
	Usage   *struct {
		Input      *int `json:"input_tokens"`
		Output     *int `json:"output_tokens"`
		CacheRead  *int `json:"cache_read_input_tokens"`
		CacheWrite *int `json:"cache_creation_input_tokens"`
	} `json:"usage"`
	ModelUsage map[string]struct {
		Cost float64 `json:"costUSD"`
	} `json:"modelUsage"`
}

// parseClaudeJSON：claude 的输出是一个 JSON 对象；认不出（旧版本、codex）就当纯文本。
func parseClaudeJSON(kind string, out []byte) (claudeResult, bool) {
	var r claudeResult
	t := bytes.TrimSpace(out)
	if kind != "claude" || len(t) == 0 || t[0] != '{' || json.Unmarshal(t, &r) != nil {
		return claudeResult{}, false
	}
	return r, true
}

// record 记一行：claude 取 usage 和 total_cost_usd（订阅，汇总时单列），模型取花费最多的那个；codex 没有用量，只记一次调用。
func (c CLIAgent) record(ctx context.Context, r claudeResult, parsed, ok bool) {
	row := usagelog.Row{Source: "chat", Thread: usagelog.ThreadOf(ctx), Provider: c.Kind + "-cli", OK: ok}
	if parsed {
		if r.Usage != nil {
			row.Input, row.Output, row.CacheRead, row.CacheWrite = r.Usage.Input, r.Usage.Output, r.Usage.CacheRead, r.Usage.CacheWrite
		}
		row.Cost = r.Cost
		best := -1.0
		for m, u := range r.ModelUsage {
			if u.Cost > best || (u.Cost == best && m < row.Model) {
				row.Model, best = m, u.Cost
			}
		}
	}
	if err := usagelog.Record(c.Home, row); err != nil {
		log.Printf("用量记不进流水账：%v", err)
	}
}

// ---------------------------------------------------------------------------- 对话存储

// Threads 把对话存在 HIRO_HOME/threads/<编号>.json（界面原样存取，Go 不解析内容）。
type Threads struct {
	Home string `json:"-"`
}

var threadID = regexp.MustCompile(`^[A-Za-z0-9_\-]{1,64}$`)

func (t *Threads) dir() string { return filepath.Join(t.Home, "threads") }

// List 返回全部对话（新的在前）。
func (t *Threads) List() []json.RawMessage {
	entries, _ := os.ReadDir(t.dir())
	type item struct {
		mod time.Time
		raw json.RawMessage
	}
	var items []item
	for _, e := range entries {
		if e.IsDir() || !strings.HasSuffix(e.Name(), ".json") {
			continue
		}
		b, err := os.ReadFile(filepath.Join(t.dir(), e.Name()))
		if err != nil || !json.Valid(b) {
			continue
		}
		info, _ := e.Info()
		items = append(items, item{info.ModTime(), b})
	}
	sort.Slice(items, func(i, j int) bool { return items[i].mod.After(items[j].mod) })
	out := []json.RawMessage{}
	for _, it := range items {
		out = append(out, it.raw)
	}
	return out
}

// Save 存一个对话。
func (t *Threads) Save(id string, thread json.RawMessage) error {
	if !threadID.MatchString(id) {
		return errors.New("对话编号不合法")
	}
	if !json.Valid(thread) {
		return errors.New("对话内容不是 JSON")
	}
	if err := os.MkdirAll(t.dir(), 0o755); err != nil {
		return err
	}
	tmp := filepath.Join(t.dir(), id+".json.tmp")
	if err := os.WriteFile(tmp, thread, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, filepath.Join(t.dir(), id+".json"))
}

// Delete 删一个对话。
func (t *Threads) Delete(id string) error {
	if !threadID.MatchString(id) {
		return errors.New("对话编号不合法")
	}
	err := os.Remove(filepath.Join(t.dir(), id+".json"))
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	return err
}
