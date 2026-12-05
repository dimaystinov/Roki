// Offline game launcher. Keep the interpreter and assets relative to the application.
package main

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
)

func launch() error {
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	root := filepath.Dir(exe)
	mode := "auto"
	if strings.Contains(strings.ToLower(filepath.Base(exe)), "manual") {
		mode = "manual"
	}
	python := filepath.Join(root, "runtime", "pythonw.exe")
	if runtime.GOOS == "darwin" {
		root = filepath.Join(root, "..", "Resources")
		python = filepath.Join(root, "runtime", "bin", "python3.11")
	}
	args := []string{"-I", "-B", filepath.Join(root, "game", "roki-ng-operator-gui", "scripts", "play_soccer.py"), mode}
	if strings.Contains(strings.ToLower(filepath.Base(exe)), "server") {
		args[3] = "server"
	}
arguments:
	for i, a := range os.Args[1:] {
		switch a {
		case "--server":
			if i+2 < len(os.Args) {
				args[2] = filepath.Join(root, "game", "roki-ng-operator-gui", "scripts", "arena_player.py")
				args = append(args[:3], os.Args[i+2:]...)
				break arguments
			} else {
				args[3] = "server"
			}
		case "--manual":
			args[3] = "manual"
		case "--smoke":
			args = append(args, a)
		}
	}
	cache, err := os.UserCacheDir()
	if err != nil {
		return err
	}
	dir := filepath.Join(cache, "RokiFootball")
	if err = os.MkdirAll(dir, 0700); err != nil {
		return err
	}
	log, err := os.CreateTemp(dir, "game-*.log")
	if err != nil {
		return err
	}
	defer log.Close()
	cmd := exec.Command(python, args...)
	cmd.Dir = root
	cmd.Env = append(os.Environ(), "PYTHONDONTWRITEBYTECODE=1")
	cmd.Stdout = log
	cmd.Stderr = log
	if err = cmd.Run(); err != nil {
		return fmt.Errorf("%w\n%s", err, log.Name())
	}
	return nil
}
func main() {
	if err := launch(); err != nil {
		msg := "Roki Football: " + err.Error()
		fmt.Fprintln(os.Stderr, msg)
		if runtime.GOOS == "darwin" {
			exec.Command("osascript", "-e", "on run argv", "-e", "display alert \"Roki Football\" message (item 1 of argv)", "-e", "end run", msg).Run()
		} else {
			cmd := exec.Command("powershell.exe", "-NoProfile", "-Command", "Add-Type -AssemblyName PresentationFramework; [void][System.Windows.MessageBox]::Show($env:ROKI_GAME_ERROR,'Roki Football')")
			cmd.Env = append(os.Environ(), "ROKI_GAME_ERROR="+msg)
			cmd.Run()
		}
		os.Exit(1)
	}
}
