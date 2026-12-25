package main

// 换数据目录（设计稿 docs/ryugi/specs/2026-12-07-data-dir-setting-design.md 2.2；12-08 用户定：只改路径，不自动复制）：
// 存储空间页选好文件夹、确认后，定下目标目录、记进指向文件，旧目录留「已搬走」标记（卸载程序看它），然后停后台服务、
// 把 HIRO_HOME 换成新目录重启。旧数据原样留在旧目录：要带过去就自己先拷（关掉初星助手、整个文件夹拷过去，再选它）。
// 新目录是空的时，重启后和新装一样重新准备运行环境。

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"github.com/egoist/mygo"
)

const (
	homeSwitchSubdir = "初星助手数据"  // 选的文件夹里已经有别的东西：放进它下面的这个子文件夹
	oldHomeMark      = "已搬走.txt" // 旧目录里：数据目录已经改到哪（installer.nsh 卸载时看到它就不把这份当成在用的数据）
)

type homeSwitcher struct {
	Home    string // 现在的数据目录
	Default string // 不设 HIRO_HOME 时会用的目录：和 Home 一样才改指向文件（自定义 HIRO_HOME 的验收环境不动默认那份）
	SysDir  string // 指向文件所在的系统目录
	// AppDir 是 Windows 安装目录：数据只许放在它下面的 data（别处卸载时 RMDir /r 不问就删，终审 Important 4）
	AppDir string
	// Hold 挡住 / 放开别的 hiro 调用（重启途中不能把后台服务又拉起来）
	Hold     func(on bool)
	Shutdown func()
	Relaunch func(newHome string)
}

// samePath / pathInside：Windows 上路径不分大小写（盘符、用户名大小写可能不同）。
func samePath(a, b string) bool {
	a, b = filepath.Clean(a), filepath.Clean(b)
	if runtime.GOOS == "windows" {
		return strings.EqualFold(a, b)
	}
	return a == b
}

func pathInside(child, parent string) bool {
	child, parent = filepath.Clean(child), filepath.Clean(parent)
	if samePath(child, parent) {
		return true
	}
	sep := string(filepath.Separator)
	p := strings.TrimSuffix(parent, sep) + sep
	if runtime.GOOS == "windows" {
		return strings.HasPrefix(strings.ToLower(child), strings.ToLower(p))
	}
	return strings.HasPrefix(child, p)
}

func dirEmpty(dir string) bool {
	entries, err := os.ReadDir(dir)
	return err == nil && len(entries) == 0
}

// usableHome：不存在、是空文件夹、或者里面就是初星助手的数据，都能直接用。
func usableHome(dir string) (ok bool, err error) {
	st, err := os.Stat(dir)
	if errors.Is(err, os.ErrNotExist) {
		return true, nil
	}
	if err != nil {
		return false, err
	}
	if !st.IsDir() {
		return false, fmt.Errorf("%s 不是文件夹，选一个文件夹", dir)
	}
	return dirEmpty(dir) || homeHasData(dir), nil
}

// copiedRuntimeFrom：dest/src 里的运行环境记着 dest 外面的绝对路径（整个旧目录被拷过来：素材包指针、可编辑安装的 .pth），
// 返回那个外面的路径；没有 src 或都指着自己返回 ""。启动准备看到装好标记就跳过，这种环境会一直用旧目录的东西（CodeRabbit #500）。
func copiedRuntimeFrom(dest string) string {
	outside := func(raw string) string {
		for _, line := range strings.Split(raw, "\n") {
			p := strings.TrimSpace(strings.TrimPrefix(line, "\xef\xbb\xbf"))
			if p == "" || strings.HasPrefix(p, "import ") || strings.HasPrefix(p, "#") || !filepath.IsAbs(p) {
				continue
			}
			if !pathInside(p, dest) {
				return p
			}
		}
		return ""
	}
	src := filepath.Join(dest, "src")
	if raw, err := os.ReadFile(filepath.Join(src, assetsPackPtrFile)); err == nil {
		if p := outside(string(raw)); p != "" {
			return p
		}
	}
	// Mac / Linux：.venv/lib/python3.x/site-packages；Windows：.venv/Lib/site-packages
	pths, _ := filepath.Glob(filepath.Join(src, ".venv", "lib", "python*", "site-packages", "*.pth"))
	more, _ := filepath.Glob(filepath.Join(src, ".venv", "Lib", "site-packages", "*.pth"))
	for _, f := range append(pths, more...) {
		if raw, err := os.ReadFile(f); err == nil {
			if p := outside(string(raw)); p != "" {
				return p
			}
		}
	}
	return ""
}

// homeTarget 定真正用的目录：选的文件夹能直接用就用它，否则用它下面的「初星助手数据」。
func homeTarget(cur, picked, appDir string) (string, error) {
	picked = filepath.Clean(picked)
	if samePath(picked, cur) {
		return "", errors.New("这就是现在的数据目录")
	}
	if pathInside(picked, cur) {
		return "", errors.New("新位置在现在的数据目录里面，换一个数据目录外面的文件夹")
	}
	dest := picked
	ok, err := usableHome(picked)
	if err != nil {
		return "", err
	}
	if !ok {
		dest = filepath.Join(picked, homeSwitchSubdir)
		if ok, err = usableHome(dest); err != nil {
			return "", err
		} else if !ok {
			return "", fmt.Errorf("%s 已经存在而且里面有别的东西，换一个空文件夹", dest)
		}
	}
	if samePath(dest, cur) {
		return "", errors.New("这就是现在的数据目录")
	}
	if from := copiedRuntimeFrom(dest); from != "" {
		return "", fmt.Errorf("%s 里的运行环境（src 文件夹）是从别处拷过来的，还指着 %s，不能直接用。"+
			"把 %s 删掉再选这个文件夹，初星助手会重新准备运行环境；资料库、对局记录、设置不受影响",
			dest, from, filepath.Join(dest, "src"))
	}
	if appDir != "" && pathInside(dest, appDir) && !samePath(dest, filepath.Join(appDir, "data")) {
		return "", fmt.Errorf("%s 在初星助手的安装目录里，卸载时会被一起删掉。放到安装目录外面，或者就用 %s", dest, filepath.Join(appDir, "data"))
	}
	return dest, nil
}

// Switch 换到 picked（或它下面的「初星助手数据」），成功就重启、返回实际用的目录；出错时什么都没改。
func (m homeSwitcher) Switch(picked string) (string, error) {
	dest, err := homeTarget(m.Home, picked, m.AppDir)
	if err != nil {
		return "", err
	}
	if err := os.MkdirAll(dest, 0o755); err != nil {
		return "", fmt.Errorf("建不了 %s：%v", dest, err)
	}
	probe := filepath.Join(dest, ".hiro-write-test")
	if err := os.WriteFile(probe, nil, 0o644); err != nil {
		return "", fmt.Errorf("%s 写不进去（%v），换一个有权限的文件夹", dest, err)
	}
	_ = os.Remove(probe)
	if samePath(m.Home, m.Default) {
		if err := writeHomePointer(m.SysDir, dest); err != nil {
			return "", fmt.Errorf("记不下新位置：%v", err)
		}
	}
	_ = os.Remove(filepath.Join(dest, oldHomeMark)) // 换回以前用过的目录：它又是在用的数据了
	note := "初星助手的数据目录已经改到 " + dest + "\n这里是改之前的数据，初星助手不再用它；要换回来，在「存储空间 · 数据目录」里选这个文件夹。\n"
	_ = os.WriteFile(filepath.Join(m.Home, oldHomeMark), []byte(note), 0o644)
	m.Hold(true)
	m.Shutdown()
	m.Relaunch(dest)
	return dest, nil
}

// newHomeSwitcher 接上真的服务和重启。
func newHomeSwitcher(home string, h *Hiro) homeSwitcher {
	sys := systemHomeDir()
	def, _ := resolveHome(homeEnv{SysDir: sys, ExeDir: exeDir(), GOOS: runtime.GOOS})
	app := ""
	if runtime.GOOS == "windows" {
		app = exeDir()
	}
	return homeSwitcher{
		Home:     home,
		Default:  def,
		SysDir:   sys,
		AppDir:   app,
		Hold:     func(on bool) { h.upgrading.Store(on) },
		Shutdown: func() { shutdownService(10 * time.Second) },
		Relaunch: func(newHome string) {
			_ = os.Setenv("HIRO_HOME", newHome) // relaunchArgs 带 --hiro-home=新目录
			mygo.App.Relaunch(relaunchArgs()...)
		},
	}
}

// pickFolder 弹系统的选文件夹对话框（要在后台线程调：mygo 把对话框交给主线程、在这里等结果）；取消返回 ""。
func pickFolder() (string, error) {
	paths, err := mygo.Dialog.Open(mygo.OpenDialogOptions{Title: "选一个放数据的文件夹", ButtonLabel: "用这里", Directory: true, CreateDirectories: true})
	if err != nil || len(paths) == 0 {
		return "", err
	}
	return paths[0], nil
}
