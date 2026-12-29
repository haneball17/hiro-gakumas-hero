package main

// 找数据目录（设计稿 docs/ryugi/specs/2026-12-07-data-dir-setting-design.md 2.1），和 Python hiro.cli.home 同一套顺序：
//  1. 环境变量 HIRO_HOME；
//  2. 指向文件 <系统目录>/location.json（{"home": "D:/Games/初星助手/data"}，正斜杠）：目标目录在就用；
//  3. 系统目录里已经有数据（老用户）：照旧用，不自动搬家；
//  4. 都没有（新装）：Windows 放安装目录下的 data（群友 12-07：全放 %APPDATA% 把 C 盘塞满），并写指向文件，
//     命令行也找得到；安装目录写不进（装在 Program Files 之类）就还用系统目录。Mac / Linux 用系统目录（.app 里不能写数据）。

import (
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"unicode/utf16"
)

const homePointerFile = "location.json"

// homeDataMarkers：判断目录里有没有初星助手的数据只看这几样（系统目录里可能只放着 location.json）。
var homeDataMarkers = []string{"settings.json", "hiro.db", "src"}

type homeEnv struct {
	Env    string // HIRO_HOME
	SysDir string // systemHomeDir()
	ExeDir string // 初星助手.exe 所在目录；拿不到时空
	GOOS   string
	// VolumeOK 是路径所在的盘在不在（移动硬盘、网络盘没挂上时为 false）；nil 用 volumeAvailable。
	VolumeOK func(path string) bool
}

// volumeAvailable 看路径所在的盘（D:\、\\server\share）在不在；没有盘符的系统一律算在。
func volumeAvailable(p string) bool {
	v := filepath.VolumeName(p)
	if v == "" {
		return true
	}
	_, err := os.Stat(v + string(filepath.Separator))
	return err == nil
}

// systemHomeDir 是原来固定的数据目录（老用户的数据、指向文件都在这里）。
func systemHomeDir() string {
	home, _ := os.UserHomeDir()
	switch runtime.GOOS {
	case "darwin":
		return filepath.Join(home, "Library", "Application Support", "hiro-console")
	case "windows":
		if a := os.Getenv("APPDATA"); a != "" {
			return filepath.Join(a, "hiro-console")
		}
		return filepath.Join(home, "AppData", "Roaming", "hiro-console")
	default:
		if x := os.Getenv("XDG_DATA_HOME"); x != "" {
			return filepath.Join(x, "hiro-console")
		}
		return filepath.Join(home, ".local", "share", "hiro-console")
	}
}

func homeHasData(dir string) bool {
	for _, m := range homeDataMarkers {
		if _, err := os.Stat(filepath.Join(dir, m)); err == nil {
			return true
		}
	}
	return false
}

// readHomePointer 读指向文件里记的目录（原样，正斜杠）；没有 / 读不了返回 ""。
func readHomePointer(sysDir string) (string, error) {
	raw, err := os.ReadFile(filepath.Join(sysDir, homePointerFile))
	if err != nil {
		return "", err
	}
	switch {
	case len(raw) >= 3 && raw[0] == 0xef && raw[1] == 0xbb && raw[2] == 0xbf:
		raw = raw[3:]
	case len(raw) >= 2 && raw[0] == 0xff && raw[1] == 0xfe:
		// 卸载时保留数据（installer.nsh）写的是 UTF-16LE 带 BOM：NSIS 的 FileWrite 会转成本机 ANSI，中文路径会坏
		u := make([]uint16, 0, len(raw)/2)
		for i := 2; i+1 < len(raw); i += 2 {
			u = append(u, uint16(raw[i])|uint16(raw[i+1])<<8)
		}
		raw = []byte(string(utf16.Decode(u)))
	}
	var v struct {
		Home string `json:"home"`
	}
	if err := json.Unmarshal(raw, &v); err != nil {
		return "", err
	}
	return v.Home, nil
}

// writeHomePointer 记下数据目录：正斜杠、无 BOM，先写临时文件再换（卸载脚本、Python 都读这个文件）。
func writeHomePointer(sysDir, home string) error {
	if err := os.MkdirAll(sysDir, 0o755); err != nil {
		return err
	}
	// 反斜杠一律换成正斜杠（不用 filepath.ToSlash：它只在 Windows 上换，在别的系统上编出来的测试会漏）
	raw, err := json.Marshal(map[string]string{"home": strings.ReplaceAll(home, `\`, "/")})
	if err != nil {
		return err
	}
	p := filepath.Join(sysDir, homePointerFile)
	tmp := p + ".tmp"
	if err := os.WriteFile(tmp, raw, 0o644); err != nil {
		return err
	}
	return os.Rename(tmp, p)
}

// resolveHome 按上面的顺序定数据目录；fresh = 第 4 步的新装默认（调用方要建目录、写指向文件）。
func resolveHome(e homeEnv) (home string, fresh bool) {
	if e.Env != "" {
		return e.Env, false
	}
	if p, err := readHomePointer(e.SysDir); err == nil && p != "" {
		target := filepath.FromSlash(p)
		if st, err := os.Stat(target); err == nil && st.IsDir() {
			return target, false
		}
		volumeOK := e.VolumeOK
		if volumeOK == nil {
			volumeOK = volumeAvailable
		}
		if !volumeOK(target) && !homeHasData(e.SysDir) {
			// 指向的盘暂时没挂上（移动硬盘、网络盘）：这次先用系统目录，不当新装、不覆盖指向文件，盘回来就接着用（终审 Important 5）
			return e.SysDir, false
		}
	}
	if homeHasData(e.SysDir) {
		return e.SysDir, false
	}
	if e.GOOS == "windows" && e.ExeDir != "" {
		return filepath.Join(e.ExeDir, "data"), true
	}
	return e.SysDir, false
}

// pickHome 在 resolveHome 之上处理新装默认：建得了安装目录下的 data 就用它并写指向文件，建不了退回系统目录。
func pickHome(e homeEnv, mkdir func(string) error) string {
	home, fresh := resolveHome(e)
	if !fresh {
		return home
	}
	if err := mkdir(home); err != nil {
		return e.SysDir
	}
	if err := writeHomePointer(e.SysDir, home); err != nil {
		return e.SysDir // 记不下来，命令行找不到它：宁可还用系统目录
	}
	return home
}

func exeDir() string {
	exe, err := os.Executable()
	if err != nil {
		return ""
	}
	if r, err := filepath.EvalSymlinks(exe); err == nil {
		exe = r
	}
	return filepath.Dir(exe)
}
