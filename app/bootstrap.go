package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"

	"github.com/egoist/mygo"
)

// 第一次打开时装 Python 环境（设计稿 §4、§11 第 1 步）：程序自带 uv（resources/<平台>/bin/uv），
// 把和安装包同版本的源码（GitHub 标签 desktop-v<版本> 的压缩包，不用 git）下到 HIRO_HOME/src，再跑仓库自己的安装脚本（scripts/setup.sh / setup.ps1：Python 3.10 → 依赖 → 游戏数据 → 自检）。
// 用户不用装 Python。国内网络连不上 PyPI 时自动换镜像。

// Step 是安装的一步。
type Step struct {
	ID    string   `json:"id"`
	Title string   `json:"title"`
	Argv  []string `json:"-"`
	Dir   string   `json:"-"`
	Env   []string `json:"-"`
	// Run 不为空时这一步是程序自己做的（下载源码），不调外部命令；say 输出一行进度。
	Run func(ctx context.Context, say func(string)) error `json:"-"`
	// Optional 为真的步骤失败只提示、不中断安装（装不上就用退路，比如 SIMD 文字识别退回 RapidOCR）。
	Optional bool `json:"optional,omitempty"`
}

// BootEnv 是做安装计划需要知道的事（测试里换成假的）。
type BootEnv struct {
	Home, Resources, GOOS string
	RepoURL, Ref          string // RepoURL / Ref 来自 HIRO_REPO_URL / HIRO_REPO_REF；Ref 不空就只下这个分支 / 标签
	Version               string // 安装包自己的版本（mygo.json 的 version），决定下载哪个标签的源码；空 = 开发版
	HTTP                  *http.Client
	Backoff               time.Duration // 下载重试前的等待（测试里调小）
	MirrorCN              bool
	DmmGameDir            string // 可选：已配置的 DMM 游戏安装目录（Windows）
	LookPath              func(string) (string, error)
	Exists                func(string) bool
	FreeBytes             func(dir string) (uint64, error) // nil：不查
}

// needFree 是装环境要的磁盘空间（Python、依赖、游戏数据、下载缓存）。2026-11-17 装 .[dev,play] 装到一半占 2.5 GB；
// #139 起只装 play，11-26 G1 第 3 轮实测装完整个数据目录 1.2 GB，原来的 6 GB 把 3.6 GB 空闲的 Mac 拦在门外（N25），留一倍余量取 3 GB。
const needFree = 3 << 30

// installedMarker 是安装脚本整个跑完后写的标记：setup.sh 第 1 步就建好了 .venv，只看 .venv 会把装了一半当成装好了。
const installedMarker = ".hiro-installed"

const (
	defaultRepoURL = "https://github.com/haneball17/hiro-gakumas-hero"
	mirrorIndex    = "https://pypi.tuna.tsinghua.edu.cn/simple"
	mirrorPython   = "https://registry.npmmirror.com/-/binary/python-build-standalone"
)

func venvPython(home, goos string) string {
	if goos == "windows" {
		return filepath.Join(home, "src", ".venv", "Scripts", "python.exe")
	}
	return filepath.Join(home, "src", ".venv", "bin", "python")
}

func dmmLedgerFile(home string) string {
	return filepath.Join(home, "dmm-ledger", "dmm-install-ledger.json")
}

func dmmComponentStep(e BootEnv, py string) Step {
	ledgerDir := filepath.Join(e.Home, "dmm-ledger")
	argv := []string{py, "-m", "hiro.devices.dmm_components", "recover", "--ledger-dir", ledgerDir, "--json"}
	if strings.TrimSpace(e.DmmGameDir) != "" {
		argv = append(argv, "--game-dir", e.DmmGameDir)
	}
	env := []string{"PYTHONUTF8=1", "HIRO_HOME=" + e.Home}
	if loc := readDmmLocale(e.Home); loc != "" {
		env = append(env, "HIRO_DMM_LOCALE="+loc)
	}

	src := filepath.Join(e.Home, "src")
	return Step{
		ID:    "dmm-components",
		Title: "检查与恢复 DMM 组件状态",
		Dir:   src,
		Env:   env,
		Argv:  argv,
	}
}

// PlanBootstrap 算出还差哪几步；已经装好时返回空。缺 uv / 磁盘不够时返回带白话提示的错误。
func PlanBootstrap(e BootEnv) ([]Step, *CliError) {
	if offlineRevision != "" {
		return nil, &CliError{Code: "offline", Message: "请用离线安装包修复运行环境"}
	}
	src := filepath.Join(e.Home, "src")
	py := venvPython(e.Home, e.GOOS)
	// 装好的判断只看 venv 的 python 和装完标记，不看 .git：新装的源码是压缩包解出来的没有 .git，以前 git clone 的旧安装照样认
	if e.Exists(py) && e.Exists(filepath.Join(src, installedMarker)) {
		// Windows 上即使已有运行环境安装标记，若存在 DMM 组件账本或配置了游戏目录，仍须检查/恢复组件状态，不能跳过
		if e.GOOS == "windows" && (strings.TrimSpace(e.DmmGameDir) != "" || e.Exists(dmmLedgerFile(e.Home))) {
			if _, err := readDmmLocaleChecked(e.Home); err != nil {
				return nil, &CliError{Code: "settings_corrupt", Message: "settings.json 无法解析，无法安全确定 DMM 语言模式：" + err.Error(), Hint: "请修复或备份后重建 settings.json"}
			}
			return []Step{dmmComponentStep(e, py)}, nil
		}
		return nil, nil
	}
	uvName := "uv"
	if e.GOOS == "windows" {
		uvName = "uv.exe"
	}
	uvDir := filepath.Join(e.Resources, "bin")
	if !e.Exists(filepath.Join(uvDir, uvName)) {
		p, err := e.LookPath("uv")
		if err != nil {
			return nil, &CliError{Code: "uv_missing", Message: "安装包缺少环境构建工具（uv）", Hint: "请重新下载完整安装包"}
		}
		uvDir = filepath.Dir(p)
	}
	if e.FreeBytes != nil {
		if free, err := e.FreeBytes(e.Home); err == nil && free < needFree {
			return nil, &CliError{Code: "disk_full", Message: fmt.Sprintf("磁盘剩余空间不足（当前 %.1f GB，需约 %d GB）", float64(free)/(1<<30), needFree>>30),
				Hint: "请清理磁盘空间后点击「重新检查」"}
		}
	}
	var steps []Step
	// 源码已经在（旧安装的 .git，或新装解出来的安装脚本）就不再下载；半截目录由下载步骤清掉重来
	if !e.Exists(filepath.Join(src, ".git")) && !e.Exists(filepath.Join(src, "scripts", "setup.sh")) {
		spec := SourceSpec{Repo: e.RepoURL, Ref: e.Ref, Dest: src, Client: e.HTTP, Backoff: e.Backoff}
		if spec.Repo == "" {
			spec.Repo = defaultRepoURL
		}
		if v := strings.TrimPrefix(strings.TrimSpace(e.Version), "v"); v != "" {
			spec.Tag = "desktop-v" + v
		}
		steps = append(steps, Step{ID: "source", Title: "下载运行环境核心组件", Dir: e.Home,
			Run: func(ctx context.Context, say func(string)) error { return FetchSource(ctx, spec, say) }})
	}
	// HIRO_SETUP_EXTRAS=play：给玩家装，不装 pytest / ruff / basedpyright 等开发工具（G3 11-26：原来装 .[dev,play]）
	env := []string{"PATH=" + uvDir + string(os.PathListSeparator) + os.Getenv("PATH"), "PYTHONUTF8=1", "HIRO_SETUP_EXTRAS=play"}
	if v := strings.TrimSpace(e.Version); v != "" { // 第 4 步下游戏数据包时比数据要求的最低版本（hiro.version）
		env = append(env, "HIRO_APP_VERSION="+strings.TrimPrefix(v, "v"))
	}
	if e.MirrorCN {
		env = append(env, "UV_INDEX_URL="+mirrorIndex, "UV_PYTHON_INSTALL_MIRROR="+mirrorPython)
	}
	setup := Step{ID: "setup", Title: "安装 Python、依赖与游戏数据（约 5 分钟）", Dir: src, Env: env,
		Argv: []string{"bash", filepath.Join(src, "scripts", "setup.sh")}}
	steps = append(steps, setup)
	if e.GOOS == "windows" {
		// SIMD 文字识别（Windows 缺省的识别后端）单独成一步：setup.ps1 里的同一项用 -NoSimd + HIRO_RAPIDOCR_ON_DEMAND=1 跳过。
		// 可选，SIMD 成功时不下载 RapidOCR（省 ~33 MB）；失败时由 --fallback-rapidocr 自动按需补装 RapidOCR 备用
		steps[len(steps)-1].Env = append(append([]string(nil), env...), "HIRO_RAPIDOCR_ON_DEMAND=1")
		steps[len(steps)-1].Argv = []string{"powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", filepath.Join(src, "scripts", "setup.ps1"), "-NoSimd"}
		steps = append(steps, Step{ID: "simd", Title: "安装 SIMD 文字识别（约 26 MB；失败时自动安装 RapidOCR 备用）", Dir: src, Env: env, Optional: true,
			Argv: []string{venvPython(e.Home, e.GOOS), filepath.Join(src, "tools", "assets", "simd_ocr.py"), "--fallback-rapidocr"}})
		if strings.TrimSpace(e.DmmGameDir) != "" || e.Exists(dmmLedgerFile(e.Home)) {
			if _, err := readDmmLocaleChecked(e.Home); err != nil {
				return nil, &CliError{Code: "settings_corrupt", Message: "settings.json 无法解析，无法安全确定 DMM 语言模式：" + err.Error(), Hint: "请修复或备份后重建 settings.json"}
			}
			steps = append(steps, dmmComponentStep(e, venvPython(e.Home, e.GOOS)))
		}
	}
	return steps, nil
}

// needMirror：3 秒内连不上 PyPI 就用国内镜像。
func needMirror(ctx context.Context) bool {
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	req, _ := http.NewRequestWithContext(ctx, "HEAD", "https://pypi.org/simple/", nil)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return true
	}
	resp.Body.Close()
	return resp.StatusCode >= 400
}

// ---------------------------------------------------------------------------- 绑定给网页

// Progress 是安装过程的一行输出。
type Progress struct {
	Step string `json:"step"`
	Line string `json:"line"`
}

// BootStatus 是安装状态。
type BootStatus struct {
	Ready bool      `json:"ready"`
	Steps []Step    `json:"steps"`
	Error *CliError `json:"error,omitempty"`
}

// Bootstrap 是安装入口（绑定给网页）。
type Bootstrap struct {
	Home string `json:"-"`
	Hiro *Hiro  `json:"-"`
	mu   sync.Mutex
	// 「更新运行环境」进行中时的取消函数和结束信号（StopUpgrade 用，G5）
	upMu     sync.Mutex
	upCancel context.CancelFunc
	upDone   chan struct{}
}

func readDmmGameDir(home string) string {
	if home != "" {
		if b, err := os.ReadFile(filepath.Join(home, "settings.json")); err == nil {
			var cfg struct {
				DmmGameDir string `json:"dmm_game_dir"`
			}
			if json.Unmarshal(b, &cfg) == nil && strings.TrimSpace(cfg.DmmGameDir) != "" {
				return strings.TrimSpace(cfg.DmmGameDir)
			}
		}
	}
	return strings.TrimSpace(os.Getenv("HIRO_DMM_GAME_DIR"))
}

// readDmmLocaleChecked 解析 DMM 语言模式：显式环境变量 HIRO_DMM_LOCALE 优先于 settings.json 的 dmm_locale。
// settings.json 不存在时返回 ("", nil)；文件存在但损坏/非对象时返回显式错误，绝不静默回退到 ja。
func readDmmLocaleChecked(home string) (string, error) {
	if envLoc := strings.TrimSpace(os.Getenv("HIRO_DMM_LOCALE")); envLoc != "" {
		return envLoc, nil
	}
	if home == "" {
		return "", nil
	}
	b, err := os.ReadFile(filepath.Join(home, "settings.json"))
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return "", nil
		}
		return "", err
	}
	var cfg struct {
		DmmLocale string `json:"dmm_locale"`
	}
	if err := json.Unmarshal(b, &cfg); err != nil {
		return "", err
	}
	return strings.TrimSpace(cfg.DmmLocale), nil
}

// readDmmLocale 解析 DMM 语言模式：显式环境变量 HIRO_DMM_LOCALE 优先于 settings.json 的 dmm_locale。
// 未设置时返回空字符串（下游缺省 ja）；若存在非空值则原样返回给调用方或校验器处理。
func readDmmLocale(home string) string {
	loc, err := readDmmLocaleChecked(home)
	if err != nil {
		return ""
	}
	return loc
}

func (b *Bootstrap) env(ctx context.Context, probeMirror bool) BootEnv {
	res, _ := mygo.App.Path(mygo.PathResources)
	e := BootEnv{Home: b.Home, Resources: res, Version: mygo.App.Version(), GOOS: runtime.GOOS, RepoURL: os.Getenv("HIRO_REPO_URL"), Ref: os.Getenv("HIRO_REPO_REF"),
		LookPath: exec.LookPath, Exists: func(p string) bool { _, err := os.Stat(p); return err == nil }, FreeBytes: freeBytes}
	if runtime.GOOS == "windows" {
		e.DmmGameDir = readDmmGameDir(b.Home)
	}
	if probeMirror {
		e.MirrorCN = needMirror(ctx)
	}
	return e
}

// Status 看还差哪几步。开发时设了 HIRO_CLI 就当已经装好。
func (b *Bootstrap) Status(ctx context.Context) BootStatus {
	if os.Getenv("HIRO_CLI") != "" {
		return BootStatus{Ready: true, Steps: []Step{}}
	}
	steps, err := PlanBootstrap(b.env(ctx, false))
	if steps == nil {
		steps = []Step{}
	}
	return BootStatus{Ready: err == nil && len(steps) == 0, Steps: steps, Error: err}
}

// Run 一步步装，每行输出经 ch 送给网页。装好后让 Hiro 改用新装的 Python。
func (b *Bootstrap) Run(ctx context.Context, ch *mygo.Channel[Progress]) error {
	return b.RunLines(ctx, func(p Progress) { _ = ch.Send(p) })
}

// RunLines 同 Run，每行输出交给 send（原生界面用）。
func (b *Bootstrap) RunLines(ctx context.Context, send func(Progress)) error {
	if !b.mu.TryLock() {
		return errors.New("已经在安装了")
	}
	defer b.mu.Unlock()
	if os.Getenv("HIRO_CLI") != "" { // 开发环境用自己的 hiro 命令，不下载也不装（和 Status 一致）
		return nil
	}
	if err := os.MkdirAll(b.Home, 0o755); err != nil {
		return err
	}
	steps, perr := PlanBootstrap(b.env(ctx, true))
	if perr != nil {
		return errors.New(perr.Message + "。" + perr.Hint)
	}
	if err := runSteps(ctx, steps, send); err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(b.Home, "src", installedMarker), []byte(time.Now().Format(time.RFC3339)+"\n"), 0o644); err != nil {
		return err
	}
	b.Hiro.reset() // 下次调用重新找 hiro（改用新装的 Python）
	return nil
}

// runSteps 一步步做；必做的步骤失败就停，Optional 的只提示。
func runSteps(ctx context.Context, steps []Step, send func(Progress)) error {
	for _, st := range steps {
		send(Progress{Step: st.ID, Line: "==> " + st.Title})
		// 可选步骤没做成：只提示，接着装后面的（设置 → 运行环境 →「重装运行环境」会再试一次）
		failed := func(err error) error {
			if st.Optional && ctx.Err() == nil {
				send(Progress{Step: st.ID, Line: "⚠ " + st.Title + "安装失败（" + err.Error() + "），不影响使用，可稍后在「设置 → 运行环境」重装"})
				return nil
			}
			return err
		}
		if st.Run != nil {
			if err := st.Run(ctx, func(line string) { send(Progress{Step: st.ID, Line: line}) }); err != nil {
				if err = failed(errors.New(st.Title + "失败：" + err.Error() + "（网络问题可以稍后重试）")); err != nil {
					return err
				}
			}
			continue
		}
		cmd := exec.CommandContext(ctx, st.Argv[0], st.Argv[1:]...)
		cmd.Dir = st.Dir
		cmd.Env = append(os.Environ(), st.Env...)
		hideWindow(cmd)
		out, err := cmd.StdoutPipe()
		if err != nil {
			return err
		}
		cmd.Stderr = cmd.Stdout
		if err := cmd.Start(); err != nil {
			if err = failed(errors.New(st.Title + "没能开始：" + err.Error())); err != nil {
				return err
			}
			continue
		}
		sc := bufio.NewScanner(out)
		sc.Buffer(make([]byte, 64*1024), 1<<20)
		for sc.Scan() {
			send(Progress{Step: st.ID, Line: sc.Text()})
		}
		if err := cmd.Wait(); err != nil {
			if err = failed(errors.New(st.Title + "失败：" + err.Error() + "（看上面的输出；网络问题可以稍后重试）")); err != nil {
				return err
			}
		}
	}
	return nil
}

// Reset 去掉「装完」标记：下次「安装」会重跑安装脚本（已有的步骤脚本自己会跳过）。设置 → 环境 → 重新安装用。
func (b *Bootstrap) Reset() error {
	err := os.Remove(filepath.Join(b.Home, "src", installedMarker))
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	return err
}
