package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"

	"github.com/egoist/mygo"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
)

// Hiro 调工具层的 hiro 命令行：界面和内置 agent 都只通过它干活（设计稿 §4）。
type Hiro struct {
	// Command 是 hiro 命令本身（不含子命令），例如 ["/…/venv/bin/python", "-m", "hiro.cli.main"]；空的时候按 ResolveHiroCommand 找。
	Command []string `json:"-"`
	// Env 只在 hiro confirm（真正开局）时加进环境：对局用的模型设置，含 DeepSeek Key。别的调用不带，减少 Key 出现的地方。
	Env func() []string `json:"-"`
	mu  sync.Mutex
	// upgrading：正在「更新运行环境」（换 HIRO_HOME/src），期间不调 hiro、不拉起后台服务（G5，#204 评审）
	upgrading atomic.Bool
}

// errUpgrading 是更新运行环境期间所有调用的回复。
func errUpgrading() Result {
	return Result{Exit: 1, Error: &CliError{Code: "upgrading", Message: "正在更新运行环境", Hint: "请等待更新完成后重试"}}
}

// 信封类型在 hiroapi 包（界面子包也用）；这里留别名，老代码不用改。
type (
	CliError = hiroapi.CliError
	Pending  = hiroapi.Pending
	Result   = hiroapi.Result
)

// PendingExit 是待确认的退出码（hiro.cli.main.PENDING_EXIT）。
const PendingExit = hiroapi.PendingExit

// ResolveHiroCommand 找 hiro 命令：HIRO_CLI（JSON 数组）> 程序自己装的环境（HIRO_HOME/src/.venv，见 bootstrap.go）> PATH 上的 hiro。
func ResolveHiroCommand() []string {
	if v := os.Getenv("HIRO_CLI"); v != "" {
		var argv []string
		if json.Unmarshal([]byte(v), &argv) == nil && len(argv) > 0 {
			return argv
		}
		return strings.Fields(v)
	}
	if py := venvPython(HiroHome(), runtime.GOOS); exists(py) {
		return []string{py, "-m", "hiro.cli.main"}
	}
	return []string{"hiro"}
}

// HiroHome 和 hiro.cli.home.hiro_home 一致：HIRO_HOME → 指向文件 → 系统目录里的老数据 → 新装默认（Windows 安装目录下 data），
// 见 home_location.go。main 启动时把结果写回 HIRO_HOME，之后的调用和子进程都直接用它。
func HiroHome() string {
	return pickHome(homeEnv{Env: os.Getenv("HIRO_HOME"), SysDir: systemHomeDir(), ExeDir: exeDir(), GOOS: runtime.GOOS},
		func(p string) error { return os.MkdirAll(p, 0o755) })
}

func (h *Hiro) command() []string {
	h.mu.Lock()
	defer h.mu.Unlock()
	if len(h.Command) == 0 {
		h.Command = ResolveHiroCommand()
	}
	return h.Command
}

// reset 让下次调用重新找 hiro（装好新环境之后）。
func (h *Hiro) reset() {
	h.mu.Lock()
	h.Command = nil
	h.mu.Unlock()
}

// Call 运行一条 hiro 命令，例如 ["info", "summary"]，返回解析后的信封。不会返回 Go 错误：失败都在 Result.Error 里。
func (h *Hiro) Call(ctx context.Context, args []string) Result {
	if h.upgrading.Load() {
		return errUpgrading()
	}
	if r, ok := h.tryService(ctx, args); ok {
		return r
	}
	if h.upgrading.Load() { // 进来时还没在更新、服务刚被更新停掉：别走命令行把服务又拉起来（#204 CodeRabbit）
		return errUpgrading()
	}
	if r, ok := prepareStartViaService(ctx, args, nil); ok {
		return r
	}
	return h.run(ctx, args, nil)
}

// SetSecret 保存一个账号或密码：值只经 stdin 交给 hiro secret set，不进命令行参数、不进日志。
func (h *Hiro) SetSecret(ctx context.Context, name string, value string) Result {
	if h.upgrading.Load() {
		return errUpgrading()
	}
	return h.run(ctx, []string{"secret", "set", name}, []byte(value))
}

// appVersion 是初星助手的版本（mygo.json），调 hiro 时放进 HIRO_APP_VERSION：游戏数据包要求的最低版本靠它比（P2，hiro.version）。测试里可换。
var appVersion = func() string { return mygo.App.Version() }

// cmdEnv 是调 hiro 时的环境。
func cmdEnv() []string {
	env := append(os.Environ(), "PYTHONUTF8=1")
	if v := strings.TrimSpace(appVersion()); v != "" {
		env = append(env, "HIRO_APP_VERSION="+v)
	}
	return env
}

func (h *Hiro) run(ctx context.Context, args []string, stdin []byte) Result {
	base := h.command()
	cmd := exec.CommandContext(ctx, base[0], append(append([]string{}, base[1:]...), args...)...)
	cmd.Env = cmdEnv()
	if h.Env != nil && len(args) > 0 && args[0] == "confirm" {
		cmd.Env = append(cmd.Env, h.Env()...)
	}
	hideWindow(cmd)
	if stdin != nil {
		cmd.Stdin = bytes.NewReader(stdin)
	}
	var stdout, stderr bytes.Buffer
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	return parseResult(cmd.Run(), stdout.String(), stderr.String())
}

// Stream 运行一条 hiro 命令，每行输出边出边交给 onLine（hiro data update 的进度），返回最后一行的信封。不走后台服务。
func (h *Hiro) Stream(ctx context.Context, args []string, onLine func(string)) Result {
	return h.stream(ctx, args, nil, onLine)
}

func (h *Hiro) PreviewStart(ctx context.Context, args []string, onPending func(Pending)) Result {
	if h.upgrading.Load() {
		return errUpgrading()
	}
	if r, ok := prepareStartViaService(ctx, args, onPending); ok {
		return r
	}
	return h.stream(ctx, args, []string{"HIRO_DESKTOP_START_PREVIEW=1"}, func(line string) {
		var frame Result
		if json.Unmarshal([]byte(line), &frame) == nil {
			showPendingFrame(frame, onPending)
		}
	})
}

func (h *Hiro) stream(ctx context.Context, args, env []string, onLine func(string)) Result {
	if h.upgrading.Load() {
		return errUpgrading()
	}
	base := h.command()
	cmd := exec.CommandContext(ctx, base[0], append(append([]string{}, base[1:]...), args...)...)
	cmd.Env = append(cmdEnv(), env...)
	hideWindow(cmd)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	out, err := cmd.StdoutPipe()
	if err != nil {
		return parseResult(err, "", "")
	}
	if err := cmd.Start(); err != nil {
		return parseResult(err, "", "")
	}
	var all strings.Builder
	sc := bufio.NewScanner(out)
	sc.Buffer(make([]byte, 64*1024), 4<<20)
	for sc.Scan() {
		line := sc.Text()
		all.WriteString(line + "\n")
		if onLine != nil {
			onLine(line)
		}
	}
	return parseResult(cmd.Wait(), all.String(), stderr.String())
}

// parseResult 把 hiro 的退出状态和输出变成信封：信封是最后一行 JSON（--follow、data update 之类会先打印事件行）。
func parseResult(err error, stdout, stderr string) Result {
	exit := 0
	var ee *exec.ExitError
	switch {
	case err == nil:
	case errors.As(err, &ee):
		exit = ee.ExitCode()
	default:
		return Result{Exit: -1, Error: &CliError{Code: "hiro_missing", Message: "未找到运行环境核心组件：" + err.Error(),
			Hint: "请前往「设置 → 运行环境」重装运行环境"}}
	}
	lines := strings.Split(strings.TrimSpace(stdout), "\n")
	var r Result
	if len(lines) == 0 || json.Unmarshal([]byte(lines[len(lines)-1]), &r) != nil {
		msg := strings.TrimSpace(stderr)
		if msg == "" {
			msg = strings.TrimSpace(stdout)
		}
		return Result{Exit: exit, Error: &CliError{Code: "bad_output", Message: badOutputMessage(msg),
			Hint: "请前往「设置 → 运行环境」检查环境"}}
	}
	r.Exit = exit
	decodePending(&r)
	return r
}

func decodePending(r *Result) {
	if r.OK && r.Exit == PendingExit {
		var d struct {
			Pending *Pending `json:"pending"`
		}
		if json.Unmarshal(r.Data, &d) == nil {
			r.Pending = d.Pending
		}
	}
}

// badOutputMessage 是 hiro 没给出信封时界面上显示的一句话。Python 的 traceback 整段丢给用户没法看（N46：用量页满屏 traceback），
// 只留最后一行异常；不是 traceback 的原样给。
func badOutputMessage(msg string) string {
	if strings.Contains(msg, "Traceback (most recent call last):") {
		lines := strings.Split(strings.TrimSpace(msg), "\n")
		last := strings.TrimSpace(lines[len(lines)-1])
		if last != "" {
			return "运行环境异常：" + last
		}
	}
	if len(msg) > 2000 { // 先认 traceback 再截断（#174 review：长 traceback 截掉开头那行就认不出了）
		msg = msg[len(msg)-2000:]
	}
	return "运行环境输出异常：" + msg
}

func exists(p string) bool {
	_, err := os.Stat(p)
	return err == nil
}
