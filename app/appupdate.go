package main

// 界面本身的更新（设置页「版本与更新」，plugins/settings/update.go）：接 mygo 的签名自动更新。
// 发布：app/mygo.json 的 updates（公钥、github、tagPrefix desktop-v）+ CI 用私钥签名（.github/workflows/desktop.yml）。
// 设计：docs/ryugi/specs/2026-11-29-desktop-update-design.md。

import (
	"context"
	"os"
	"path/filepath"
	"sync"

	"github.com/egoist/mygo"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/settings"
)

// mygoUpdater 把 mygo.Updater 包成 settings.AppUpdater；记住最近一次 Check 到的版本给 Install 用。
type mygoUpdater struct {
	mu   sync.Mutex
	last *mygo.Update

	enOnce  sync.Once
	enabled bool
}

// Enabled 只探测一次：mygo 每次都在安装目录旁建、删临时目录试写，界面每帧都会问（#224 评审）；运行期间安装位置不会变。
func (u *mygoUpdater) Enabled() bool {
	if offlineRevision != "" {
		return false
	}
	u.enOnce.Do(func() { u.enabled = mygo.Updater.Enabled() })
	return u.enabled
}

func (u *mygoUpdater) Version() string { return mygo.App.Version() }

func (u *mygoUpdater) Check(ctx context.Context, beta bool) (*settings.AppRelease, error) {
	if offlineRevision != "" {
		return nil, errNoUpdate
	}
	mygo.Updater.SetPrereleases(beta)
	up, err := mygo.Updater.Check(ctx)
	if err == nil { // 查失败（断网等）时留着上次查到的版本，界面还显示着「下载并重启」（CodeRabbit #224）
		u.mu.Lock()
		u.last = up
		u.mu.Unlock()
	}
	if err != nil || up == nil {
		return nil, err
	}
	return &settings.AppRelease{Version: up.Version, Notes: up.Notes}, nil
}

func (u *mygoUpdater) Install(ctx context.Context, progress func(done, total int64)) error {
	if offlineRevision != "" {
		return errNoUpdate
	}
	u.mu.Lock()
	up := u.last
	u.mu.Unlock()
	if up == nil {
		return errNoUpdate
	}
	return up.Install(ctx, progress)
}

func (u *mygoUpdater) Relaunch() { mygo.App.Relaunch(relaunchArgs()...) }

// hiroHomeFlag 是重启时带 HIRO_HOME 的参数：mac 上 mygo 经 open 重开，启动时的环境变量带不过去，
// 自定义了 HIRO_HOME（验收环境、local-update.sh 打开的）不带上就会落到默认目录（#224 评审第 9 条）。
const hiroHomeFlag = "--hiro-home="

func relaunchArgs() []string {
	if v := os.Getenv("HIRO_HOME"); v != "" {
		return []string{hiroHomeFlag + v}
	}
	return nil
}

type updateErr string

func (e updateErr) Error() string { return string(e) }

const errNoUpdate = updateErr("没有可装的新版本，先点「检查更新」")

// runtimeUpgradeFlag 是「界面刚自己更新、重启后接着更新运行环境」的标记文件。
const runtimeUpgradeFlag = "upgrade-runtime-after-relaunch"

func markRuntimeUpgrade(home string) func() {
	return func() { _ = os.WriteFile(filepath.Join(home, runtimeUpgradeFlag), []byte("1"), 0o644) }
}

func takeRuntimeUpgrade(home string) func() bool {
	return func() bool {
		p := filepath.Join(home, runtimeUpgradeFlag)
		if _, err := os.Stat(p); err != nil {
			return false
		}
		_ = os.Remove(p)
		return true
	}
}

// runtimeInfo 读 HIRO_HOME/src/.hiro-source.json：发布版标签，或本机换进去的代码（tools/desktop/local-update.sh 写 source=local）。
func runtimeInfo(home string) func() settings.RuntimeInfo {
	return func() settings.RuntimeInfo {
		si, ok := loadSourceInfo(filepath.Join(home, "src"))
		if !ok {
			return settings.RuntimeInfo{}
		}
		return settings.RuntimeInfo{Source: si.Source, Ref: si.Ref, Commit: si.Commit}
	}
}
