package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
)

var offlineRevision string

func configureOffline(dir string) error {
	python := filepath.Join(dir, "runtime", "python.exe")
	if !exists(python) || !exists(filepath.Join(dir, "src", "hiro", "cli", "main.py")) {
		return fmt.Errorf("离线运行环境不完整，请重新安装")
	}
	argv, err := json.Marshal([]string{python, "-I", "-m", "hiro.cli.main"})
	if err != nil {
		return err
	}
	for k, v := range map[string]string{
		"HIRO_HOME":             filepath.Join(dir, "..", "..", "data"),
		"HIRO_CLI":              string(argv),
		"HIRO_OFFLINE_REVISION": offlineRevision,
		"PYTHONNOUSERSITE":      "1",
		"PYTHONPATH":            "",
		"PYTHONHOME":            "",
	} {
		if err := os.Setenv(k, v); err != nil {
			return err
		}
	}
	return nil
}

func holdActiveVersion(dir string) (*os.File, error) {
	f, err := os.Open(filepath.Join(dir, "..", "..", "active.json"))
	if err != nil {
		return nil, err
	}
	var active struct{ Current string }
	if json.NewDecoder(f).Decode(&active) != nil || active.Current != filepath.Base(dir) {
		f.Close()
		return nil, fmt.Errorf("请从离线安装器启动当前版本")
	}
	return f, nil
}
