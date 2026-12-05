//go:build windows

package main

import (
	"archive/zip"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"
)

// The app, scripts, web interface, and the two supplied Windows dependencies
// are compiled into this launcher. Python and FFmpeg are provisioned privately
// beside the launcher on first run, without a machine-wide installation.
//
//go:embed all:payload
var embedded embed.FS

//go:embed update-config.json
var updateConfigJSON []byte

// appVersion is overridden by the Windows release workflow from the Git tag.
var appVersion = "0.7.10"

const (
	productName   = "PressPlayAnime Media Studio"
	pythonVersion = "3.13.17"
	pythonZipURL  = "https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip"
	getPipURL     = "https://bootstrap.pypa.io/get-pip.py"
	ffmpegZipURL  = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
	ffmpegHashURL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip.sha256"
)

var state = struct {
	sync.RWMutex
	Stage    string `json:"stage"`
	Detail   string `json:"detail"`
	Progress int    `json:"progress"`
	Ready    bool   `json:"ready"`
	AppURL   string `json:"app_url"`
	Error    string `json:"error"`
	DataDir  string `json:"data_dir"`
}{Stage: "Starting", Detail: "Preparing the local application", Progress: 1}

type desktopUpdateSnapshot struct {
	Status           string `json:"status"`
	Detail           string `json:"detail"`
	Progress         int    `json:"progress"`
	CurrentVersion   string `json:"current_version"`
	AvailableVersion string `json:"available_version,omitempty"`
	ReadyToInstall   bool   `json:"ready_to_install"`
	Error            string `json:"error,omitempty"`
}

var desktopUpdateState = struct {
	sync.RWMutex
	desktopUpdateSnapshot
}{desktopUpdateSnapshot: desktopUpdateSnapshot{Status: "idle", Detail: "Updates have not been checked yet", CurrentVersion: appVersion}}
var desktopUpdateCheckMu sync.Mutex
var launcherControlToken string

var backendMu sync.Mutex
var backendCmd *exec.Cmd
var backendDone chan error
var backendJob syscall.Handle

var desktopMu sync.Mutex
var desktopCmd *exec.Cmd
var desktopDone chan error
var desktopJob syscall.Handle

var launcherInstanceMutex syscall.Handle

const windowsErrorAlreadyExists = 183

func acquireLauncherInstanceMutex() (bool, error) {
	kernel32 := syscall.NewLazyDLL("kernel32.dll")
	create := kernel32.NewProc("CreateMutexW")
	name, _ := syscall.UTF16PtrFromString(`Local\PressPlayAnimeMediaStudio_Launcher`)
	h, _, callErr := create.Call(0, 0, uintptr(unsafe.Pointer(name)))
	if h == 0 {
		return false, fmt.Errorf("CreateMutexW failed: %v", callErr)
	}
	if errno, ok := callErr.(syscall.Errno); ok && uint32(errno) == windowsErrorAlreadyExists {
		_ = syscall.CloseHandle(syscall.Handle(h))
		return false, nil
	}
	launcherInstanceMutex = syscall.Handle(h)
	return true, nil
}

func closeLauncherInstanceMutex() {
	if launcherInstanceMutex != 0 {
		_ = syscall.CloseHandle(launcherInstanceMutex)
		launcherInstanceMutex = 0
	}
}

// updateHelperInProgress prevents a fresh launcher from racing the helper while
// it replaces the executable on disk after the previous app instance exits.
func updateHelperInProgress() bool {
	kernel32 := syscall.NewLazyDLL("kernel32.dll")
	open := kernel32.NewProc("OpenMutexW")
	name, _ := syscall.UTF16PtrFromString(`Local\PressPlayAnimeMediaStudio_Update`)
	h, _, _ := open.Call(0x00100000, 0, uintptr(unsafe.Pointer(name))) // SYNCHRONIZE
	if h == 0 {
		return false
	}
	_ = syscall.CloseHandle(syscall.Handle(h))
	return true
}

func newInstanceID() (string, error) {
	var data [20]byte
	if _, err := rand.Read(data[:]); err != nil {
		return "", err
	}
	return hex.EncodeToString(data[:]), nil
}

// JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE is the Windows kill-on-last-handle-close flag.
const jobObjectLimitKillOnJobClose = 0x00002000

type jobObjectBasicLimitInformation struct {
	PerProcessUserTimeLimit int64
	PerJobUserTimeLimit     int64
	LimitFlags              uint32
	MinimumWorkingSetSize   uintptr
	MaximumWorkingSetSize   uintptr
	ActiveProcessLimit      uint32
	Affinity                uintptr
	PriorityClass           uint32
	SchedulingClass         uint32
}

// createKillOnCloseJob creates a Windows Job Object whose entire process tree
// is terminated automatically when the launcher closes its handle.
func createKillOnCloseJob() (syscall.Handle, error) {
	kernel32 := syscall.NewLazyDLL("kernel32.dll")
	create := kernel32.NewProc("CreateJobObjectW")
	setInfo := kernel32.NewProc("SetInformationJobObject")
	h, _, callErr := create.Call(0, 0)
	if h == 0 {
		return 0, fmt.Errorf("CreateJobObjectW failed: %v", callErr)
	}
	info := jobObjectBasicLimitInformation{LimitFlags: jobObjectLimitKillOnJobClose}
	// JobObjectBasicLimitInformation = 2.
	ok, _, callErr := setInfo.Call(h, 2, uintptr(unsafe.Pointer(&info)), unsafe.Sizeof(info))
	if ok == 0 {
		syscall.CloseHandle(syscall.Handle(h))
		return 0, fmt.Errorf("SetInformationJobObject failed: %v", callErr)
	}
	return syscall.Handle(h), nil
}

func assignProcessToJob(job syscall.Handle, pid int) error {
	kernel32 := syscall.NewLazyDLL("kernel32.dll")
	openProcess := kernel32.NewProc("OpenProcess")
	assign := kernel32.NewProc("AssignProcessToJobObject")
	// PROCESS_TERMINATE | PROCESS_SET_QUOTA are required for assignment.
	process, _, callErr := openProcess.Call(0x0001|0x0100, 0, uintptr(uint32(pid)))
	if process == 0 {
		return fmt.Errorf("OpenProcess failed: %v", callErr)
	}
	defer syscall.CloseHandle(syscall.Handle(process))
	ok, _, callErr := assign.Call(uintptr(job), process)
	if ok == 0 {
		return fmt.Errorf("AssignProcessToJobObject failed: %v", callErr)
	}
	return nil
}

func closeBackendJob() {
	backendMu.Lock()
	job := backendJob
	backendJob = 0
	backendMu.Unlock()
	if job != 0 {
		// Closing this handle kills any remaining backend descendants.
		_ = syscall.CloseHandle(job)
	}
}

// startDesktopHost opens the bootstrap status page in the standalone
// PyInstaller-packaged pywebview process. The status page later navigates that
// same native window to the FastAPI UI; no external browser is launched.
func startDesktopHost(dataDir, statusURL string) error {
	hostDir := filepath.Join(dataDir, "app", "desktop_host")
	hostExe := filepath.Join(hostDir, "desktop_host.exe")
	if _, err := os.Stat(hostExe); err != nil {
		return fmt.Errorf("The native desktop host is missing (%s). Rebuild the Windows application with Build-Windows-EXE.bat so PyInstaller can package and embed it: %w", hostExe, err)
	}
	// PyInstaller 6 places the interpreter DLL and collected runtime files in
	// an underscore-prefixed _internal directory. Go's plain `//go:embed`
	// pattern omits underscore-prefixed paths, so the launcher uses
	// `all:payload` and verifies the interpreter DLL before starting the host.
	pythonDLL := filepath.Join(hostDir, "_internal", "python313.dll")
	if _, err := os.Stat(pythonDLL); err != nil {
		return fmt.Errorf("the native desktop host is incomplete: its bundled Python runtime is missing (%s). Rebuild with the updated source using `//go:embed all:payload`: %w", pythonDLL, err)
	}
	logFile, err := os.OpenFile(filepath.Join(dataDir, "desktop-host.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0644)
	if err != nil {
		return err
	}
	cmd := exec.Command(hostExe, statusURL)
	cmd.Dir = hostDir
	cmd.Env = append(os.Environ(), "PPA_APP_DATA_DIR="+dataDir)
	cmd.Stdout, cmd.Stderr = logFile, logFile
	if err := cmd.Start(); err != nil {
		_ = logFile.Close()
		return fmt.Errorf("could not start the native WebView window: %w", err)
	}

	job, jobErr := createKillOnCloseJob()
	if jobErr != nil {
		logLine(dataDir, "WARNING: could not create desktop-host process Job Object: "+jobErr.Error())
	} else if assignErr := assignProcessToJob(job, cmd.Process.Pid); assignErr != nil {
		logLine(dataDir, "WARNING: could not assign desktop host to process Job Object: "+assignErr.Error())
		_ = syscall.CloseHandle(job)
	} else {
		desktopMu.Lock()
		desktopJob = job
		desktopMu.Unlock()
	}

	done := make(chan error, 1)
	desktopMu.Lock()
	desktopCmd = cmd
	desktopDone = done
	desktopMu.Unlock()
	go func() {
		waitErr := cmd.Wait()
		_ = logFile.Close()
		done <- waitErr
		close(done)
	}()
	logLine(dataDir, "Started the native pywebview desktop host")

	// Catch immediate failures such as a missing WebView2 Runtime while
	// allowing slower machines time to initialize the native window.
	time.Sleep(1200 * time.Millisecond)
	select {
	case hostErr, ok := <-done:
		if !ok || hostErr == nil {
			return errors.New("The native desktop window closed during startup. Check desktop-host.log for details.")
		}
		return fmt.Errorf("The native desktop window could not start: %w. Check desktop-host.log for details", hostErr)
	default:
		return nil
	}
}

// closeDesktopJob shuts down the WebView host and any renderer processes it
// owns. Taskkill is the fallback when Windows refuses Job Object assignment.
func closeDesktopJob() {
	desktopMu.Lock()
	job := desktopJob
	cmd := desktopCmd
	desktopJob = 0
	desktopMu.Unlock()
	if job != 0 {
		_ = syscall.CloseHandle(job)
		return
	}
	if cmd != nil && cmd.Process != nil {
		taskkill := filepath.Join(os.Getenv("SystemRoot"), "System32", "taskkill.exe")
		if _, err := os.Stat(taskkill); err != nil {
			taskkill = "taskkill.exe"
		}
		kill := exec.Command(taskkill, "/PID", fmt.Sprint(cmd.Process.Pid), "/T", "/F")
		kill.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
		_ = kill.Run()
	}
}

func setState(stage, detail string, progress int) {
	state.Lock()
	state.Stage, state.Detail, state.Progress = stage, detail, progress
	if state.Progress < 0 {
		state.Progress = 0
	}
	if state.Progress > 100 {
		state.Progress = 100
	}
	state.Unlock()
}

func setError(err error) {
	state.Lock()
	state.Error = err.Error()
	state.Stage = "Setup could not finish"
	state.Detail = "See the setup log for details."
	state.Ready = false
	state.Unlock()
}

func statusJSON() []byte {
	state.RLock()
	snapshot := struct {
		Stage    string `json:"stage"`
		Detail   string `json:"detail"`
		Progress int    `json:"progress"`
		Ready    bool   `json:"ready"`
		AppURL   string `json:"app_url"`
		Error    string `json:"error"`
		DataDir  string `json:"data_dir"`
	}{Stage: state.Stage, Detail: state.Detail, Progress: state.Progress,
		Ready: state.Ready, AppURL: state.AppURL, Error: state.Error, DataDir: state.DataDir}
	state.RUnlock()
	b, _ := json.Marshal(snapshot)
	return b
}

const statusHTML = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>PressPlayAnime Media Studio</title>
<style>
:root{color-scheme:dark;font-family:Segoe UI,Arial,sans-serif;background:#10141d;color:#eef2f8}*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;background:radial-gradient(ellipse at top,#202b40,#10141d 62%)}main{width:min(620px,calc(100% - 32px));padding:34px;border:1px solid #303c50;border-radius:18px;background:#171e2a;box-shadow:0 22px 80px #0008}h1{font-size:26px;margin:0 0 7px}.sub{color:#a8b4c7;margin:0 0 32px}.row{display:flex;justify-content:space-between;gap:14px;margin:0 0 12px}.stage{font-size:17px;font-weight:650}.pct{color:#aab7ca;font-variant-numeric:tabular-nums}.track{height:10px;background:#2b3546;border-radius:99px;overflow:hidden}.bar{height:100%;width:1%;background:linear-gradient(90deg,#45a3ff,#6bd3ba);border-radius:99px;transition:width .25s}.detail{color:#aab7ca;font-size:14px;line-height:1.5;margin-top:15px;min-height:42px}.note{margin-top:28px;border-top:1px solid #303c50;padding-top:17px;color:#8f9cb0;font-size:12px;line-height:1.5}.error{display:none;margin-top:20px;padding:14px;border-radius:9px;background:#45232a;color:#ffdce1;white-space:pre-wrap;overflow-wrap:anywhere}.path{color:#9bb9db;font-size:12px;margin-top:13px;overflow-wrap:anywhere}
</style></head><body><main><h1>PressPlayAnime Media Studio</h1><p class="sub">Preparing your local video encoding and Backblaze workspace</p><div class="row"><div class="stage" id="stage">Starting</div><div class="pct" id="pct">1%</div></div><div class="track"><div class="bar" id="bar"></div></div><div class="detail" id="detail">Preparing the local application</div><div id="path" class="path"></div><div id="error" class="error"></div><div class="note">First launch checks saved paths, PATH, standard application folders, and local fixed drives for FFmpeg, FFprobe, Shaka Packager, and the Backblaze B2 CLI before installing anything missing. Only missing dependencies are provisioned. The app's private Python runtime is installed alongside the application.</div></main>
<script>
async function tick(){try{const r=await fetch('/status',{cache:'no-store'});const s=await r.json();document.getElementById('stage').textContent=s.stage;document.getElementById('detail').textContent=s.detail;document.getElementById('pct').textContent=s.progress+'%';document.getElementById('bar').style.width=s.progress+'%';document.getElementById('path').textContent=s.data_dir?'Application files: '+s.data_dir:'';if(s.error){const e=document.getElementById('error');e.style.display='block';e.textContent=s.error+'\n\nPlease check bootstrap.log in the application data folder.';}if(s.ready&&s.app_url){document.getElementById('detail').textContent='Setup complete. Opening the application…';location.replace(s.app_url);return;}}catch(e){}setTimeout(tick,800)}tick();
</script></body></html>`

func startStatusServer(dataDir, controlToken string) (string, error) {
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return "", err
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || !isLocal(r) {
			http.Error(w, "Forbidden", http.StatusForbidden)
			return
		}
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Cache-Control", "no-store")
		_, _ = io.WriteString(w, statusHTML)
	})
	mux.HandleFunc("/status", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || !isLocal(r) {
			http.Error(w, "Forbidden", http.StatusForbidden)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Cache-Control", "no-store")
		_, _ = w.Write(statusJSON())
	})
	controlAllowed := func(w http.ResponseWriter, r *http.Request, method string) bool {
		if r.Method != method || !isLocal(r) || controlToken == "" || r.Header.Get("X-PPA-Launcher-Token") != controlToken {
			http.Error(w, "Forbidden", http.StatusForbidden)
			return false
		}
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("Content-Type", "application/json")
		return true
	}
	mux.HandleFunc("/update/status", func(w http.ResponseWriter, r *http.Request) {
		if !controlAllowed(w, r, http.MethodGet) {
			return
		}
		_, _ = w.Write(desktopUpdateStatusJSON())
	})
	mux.HandleFunc("/update/check", func(w http.ResponseWriter, r *http.Request) {
		if !controlAllowed(w, r, http.MethodPost) {
			return
		}
		if err := startManualDesktopUpdateCheck(dataDir); err != nil {
			w.WriteHeader(http.StatusConflict)
			_, _ = io.WriteString(w, `{"error":"`+jsonEscape(err.Error())+`"}`)
			return
		}
		w.WriteHeader(http.StatusAccepted)
		_, _ = w.Write(desktopUpdateStatusJSON())
	})
	server := &http.Server{Handler: mux, ReadHeaderTimeout: 3 * time.Second}
	go server.Serve(listener)
	return "http://" + listener.Addr().String() + "/", nil
}

func jsonEscape(value string) string {
	data, _ := json.Marshal(value)
	if len(data) >= 2 {
		return string(data[1 : len(data)-1])
	}
	return ""
}

func desktopUpdateStatusJSON() []byte {
	desktopUpdateState.RLock()
	snapshot := desktopUpdateState.desktopUpdateSnapshot
	desktopUpdateState.RUnlock()
	data, _ := json.Marshal(snapshot)
	return data
}

func setDesktopUpdateState(status, detail, version string, progress int, ready bool, errText string) {
	if progress < 0 {
		progress = 0
	}
	if progress > 100 {
		progress = 100
	}
	desktopUpdateState.Lock()
	desktopUpdateState.Status = status
	desktopUpdateState.Detail = detail
	desktopUpdateState.Progress = progress
	desktopUpdateState.CurrentVersion = appVersion
	desktopUpdateState.AvailableVersion = version
	desktopUpdateState.ReadyToInstall = ready
	desktopUpdateState.Error = errText
	desktopUpdateState.Unlock()
}

func isLocal(r *http.Request) bool {
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		return false
	}
	ip := net.ParseIP(host)
	return ip != nil && ip.IsLoopback()
}

func messageBox(title, message string, flags uintptr) {
	user32 := syscall.NewLazyDLL("user32.dll")
	proc := user32.NewProc("MessageBoxW")
	t, _ := syscall.UTF16PtrFromString(title)
	m, _ := syscall.UTF16PtrFromString(message)
	proc.Call(0, uintptr(unsafe.Pointer(m)), uintptr(unsafe.Pointer(t)), flags)
}

func appDataDirectory() (string, error) {
	exe, err := os.Executable()
	if err != nil {
		return "", err
	}
	exeDir := filepath.Dir(exe)
	candidate := filepath.Join(exeDir, "PressPlayAnimeMediaStudio_Data")
	if err := os.MkdirAll(candidate, 0755); err == nil {
		test := filepath.Join(candidate, ".write-test")
		if f, e := os.Create(test); e == nil {
			f.Close()
			os.Remove(test)
			return candidate, nil
		}
	}
	local := os.Getenv("LOCALAPPDATA")
	if local == "" {
		return "", errors.New("LOCALAPPDATA is unavailable and the application folder is not writable")
	}
	fallback := filepath.Join(local, "PressPlayAnimeMediaStudio")
	if err := os.MkdirAll(fallback, 0755); err != nil {
		return "", err
	}
	return fallback, nil
}

func logLine(dataDir, line string) {
	_ = os.MkdirAll(dataDir, 0755)
	f, err := os.OpenFile(filepath.Join(dataDir, "bootstrap.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0644)
	if err == nil {
		defer f.Close()
		fmt.Fprintf(f, "%s  %s\r\n", time.Now().Format(time.RFC3339), line)
	}
}

func extractEmbedded(dataDir string) error {
	appRoot := filepath.Join(dataDir, "app")
	return fs.WalkDir(embedded, "payload", func(path string, d fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		if d.IsDir() {
			return nil
		}
		rel, err := filepath.Rel("payload", path)
		if err != nil {
			return err
		}
		dest := filepath.Join(appRoot, rel)
		if err := os.MkdirAll(filepath.Dir(dest), 0755); err != nil {
			return err
		}
		content, err := embedded.ReadFile(path)
		if err != nil {
			return err
		}
		if old, err := os.ReadFile(dest); err == nil && len(old) == len(content) {
			// Re-extract if content differs; length alone is not a correctness check.
			if string(old) == string(content) {
				return nil
			}
		}
		return os.WriteFile(dest, content, 0644)
	})
}

func httpDownload(url, dest, label string, minPct, maxPct int, dataDir string) (string, error) {
	client := &http.Client{Timeout: 0}
	req, err := http.NewRequest(http.MethodGet, url, nil)
	if err != nil {
		return "", err
	}
	req.Header.Set("User-Agent", "PressPlayAnime-Media-Studio/1.0")
	resp, err := client.Do(req)
	if err != nil {
		return "", fmt.Errorf("%s download failed: %w", label, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return "", fmt.Errorf("%s download returned HTTP %s", label, resp.Status)
	}
	if err := os.MkdirAll(filepath.Dir(dest), 0755); err != nil {
		return "", err
	}
	f, err := os.Create(dest)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	total := resp.ContentLength
	buf := make([]byte, 1024*1024)
	var done int64
	lastUpdate := time.Now()
	for {
		n, readErr := resp.Body.Read(buf)
		if n > 0 {
			if _, err := f.Write(buf[:n]); err != nil {
				return "", err
			}
			h.Write(buf[:n])
			done += int64(n)
			if total > 0 && time.Since(lastUpdate) > 300*time.Millisecond {
				pct := minPct + int(float64(maxPct-minPct)*float64(done)/float64(total))
				setState(label, fmt.Sprintf("Downloaded %.1f / %.1f MB", float64(done)/(1024*1024), float64(total)/(1024*1024)), pct)
				lastUpdate = time.Now()
			}
		}
		if readErr == io.EOF {
			break
		}
		if readErr != nil {
			return "", readErr
		}
	}
	if done == 0 {
		return "", fmt.Errorf("%s download was empty", label)
	}
	if err := f.Sync(); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

func fetchText(url string) (string, error) {
	client := &http.Client{Timeout: 45 * time.Second}
	req, _ := http.NewRequest(http.MethodGet, url, nil)
	req.Header.Set("User-Agent", "PressPlayAnime-Media-Studio/1.0")
	resp, err := client.Do(req)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return "", fmt.Errorf("HTTP %s", resp.Status)
	}
	b, err := io.ReadAll(io.LimitReader(resp.Body, 128*1024))
	return string(b), err
}

func safeUnzip(zipPath, destination string, binOnly bool) error {
	r, err := zip.OpenReader(zipPath)
	if err != nil {
		return err
	}
	defer r.Close()
	for _, zf := range r.File {
		name := strings.ReplaceAll(zf.Name, "\\", "/")
		if strings.HasPrefix(name, "/") || strings.Contains(name, "../") || strings.Contains(name, ":") {
			continue
		}
		var rel string
		if binOnly {
			parts := strings.Split(name, "/")
			idx := -1
			for i, p := range parts {
				if strings.EqualFold(p, "bin") {
					idx = i
					break
				}
			}
			if idx < 0 || idx+1 >= len(parts) {
				continue
			}
			rel = filepath.Join(parts[idx+1:]...)
		} else {
			rel = filepath.FromSlash(name)
		}
		if rel == "." || rel == "" {
			continue
		}
		out := filepath.Join(destination, rel)
		if !strings.HasPrefix(strings.ToLower(filepath.Clean(out)), strings.ToLower(filepath.Clean(destination)+string(os.PathSeparator))) {
			continue
		}
		if zf.FileInfo().IsDir() {
			_ = os.MkdirAll(out, 0755)
			continue
		}
		if err := os.MkdirAll(filepath.Dir(out), 0755); err != nil {
			return err
		}
		rc, err := zf.Open()
		if err != nil {
			return err
		}
		wf, err := os.Create(out)
		if err != nil {
			rc.Close()
			return err
		}
		_, copyErr := io.Copy(wf, rc)
		closeErr := wf.Close()
		rc.Close()
		if copyErr != nil {
			return copyErr
		}
		if closeErr != nil {
			return closeErr
		}
	}
	return nil
}

func runHidden(exe, dir string, args ...string) (string, error) {
	cmd := exec.Command(exe, args...)
	cmd.Dir = dir
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	out, err := cmd.CombinedOutput()
	if err != nil {
		return string(out), fmt.Errorf("%s %s failed: %v\n%s", filepath.Base(exe), strings.Join(args, " "), err, tail(string(out), 1800))
	}
	return string(out), nil
}

func tail(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return s[len(s)-n:]
}

func ensurePython(dataDir string) (string, error) {
	pythonDir := filepath.Join(dataDir, "python")
	pythonExe := filepath.Join(pythonDir, "python.exe")
	sitePackages := filepath.Join(pythonDir, "Lib", "site-packages")
	appRoot := filepath.Join(dataDir, "app")
	requirementsPath := filepath.Join(appRoot, "requirements.txt")
	requirementsBytes, err := os.ReadFile(requirementsPath)
	if err != nil {
		return "", fmt.Errorf("could not read the embedded application requirements: %w", err)
	}
	requirementsDigest := sha256.Sum256(requirementsBytes)
	requirementsHash := hex.EncodeToString(requirementsDigest[:])
	requirementsMarker := filepath.Join(pythonDir, ".ppa-requirements-sha256")

	if _, err := os.Stat(pythonExe); err == nil {
		if _, e := os.Stat(filepath.Join(sitePackages, "fastapi")); e == nil {
			if _, e = runHidden(pythonExe, dataDir, "-c", "import fastapi, uvicorn, pydantic"); e == nil {
				installedHashBytes, _ := os.ReadFile(requirementsMarker)
				if strings.TrimSpace(string(installedHashBytes)) == requirementsHash {
					return pythonDir, nil
				}
				setState("Updating application libraries", "The desktop app was updated; checking and installing any newly required Python packages", 35)
				out, installErr := runHidden(pythonExe, appRoot, "-m", "pip", "install", "--disable-pip-version-check", "--no-warn-script-location", "--no-cache-dir", "--upgrade", "--target", sitePackages, "-r", requirementsPath)
				logLine(dataDir, "Python dependency refresh: "+tail(out, 6000))
				if installErr != nil {
					return "", fmt.Errorf("the updated application's Python dependencies could not be installed: %w", installErr)
				}
				if _, err := runHidden(pythonExe, appRoot, "-c", "import fastapi, uvicorn, pydantic; print('runtime libraries OK')"); err != nil {
					return "", err
				}
				if err := os.WriteFile(requirementsMarker, []byte(requirementsHash), 0644); err != nil {
					return "", err
				}
				logLine(dataDir, "Application Python dependencies are current for embedded requirements SHA-256 "+requirementsHash)
				return pythonDir, nil
			}
		}
	}
	setState("Setting up private Python", "Downloading the Windows embeddable Python runtime (no system-wide install)", 5)
	logLine(dataDir, "Downloading Python "+pythonVersion)
	zipPath := filepath.Join(dataDir, "downloads", "python-embed.zip")
	if _, err := httpDownload(pythonZipURL, zipPath, "Downloading private Python runtime", 5, 28, dataDir); err != nil {
		return "", err
	}
	if err := os.RemoveAll(pythonDir); err != nil {
		return "", err
	}
	if err := os.MkdirAll(pythonDir, 0755); err != nil {
		return "", err
	}
	setState("Installing private Python", "Extracting the embedded runtime", 29)
	if err := safeUnzip(zipPath, pythonDir, false); err != nil {
		return "", err
	}
	pthMatches, _ := filepath.Glob(filepath.Join(pythonDir, "python*._pth"))
	if len(pthMatches) == 0 {
		return "", errors.New("The Python embeddable package did not include its expected ._pth configuration")
	}
	pthPath := pthMatches[0]
	pth, err := os.ReadFile(pthPath)
	if err != nil {
		return "", err
	}
	lines := strings.Split(strings.ReplaceAll(string(pth), "\r\n", "\n"), "\n")
	kept := make([]string, 0, len(lines)+2)
	for _, line := range lines {
		trim := strings.TrimSpace(line)
		if strings.EqualFold(trim, "import site") || strings.EqualFold(trim, "Lib\\site-packages") || strings.EqualFold(trim, "Lib/site-packages") {
			continue
		}
		if strings.HasPrefix(trim, "#import site") {
			continue
		}
		kept = append(kept, line)
	}
	kept = append(kept, "Lib\\site-packages", "import site")
	if err := os.WriteFile(pthPath, []byte(strings.Join(kept, "\r\n")), 0644); err != nil {
		return "", err
	}
	if err := os.MkdirAll(sitePackages, 0755); err != nil {
		return "", err
	}
	setState("Installing private Python", "Installing pip inside the application's private runtime", 31)
	getPip := filepath.Join(pythonDir, "get-pip.py")
	if _, err := httpDownload(getPipURL, getPip, "Downloading pip bootstrap", 31, 34, dataDir); err != nil {
		return "", err
	}
	if out, err := runHidden(pythonExe, pythonDir, getPip, "--no-warn-script-location", "--no-cache-dir", "--target", sitePackages); err != nil {
		return "", fmt.Errorf("Could not install the private package installer: %w", err)
	} else {
		logLine(dataDir, "pip bootstrap: "+tail(out, 3000))
	}
	setState("Installing application libraries", "Installing FastAPI, Uvicorn, Pydantic, and their Windows-compatible wheels", 36)
	out, err := runHidden(pythonExe, appRoot, "-m", "pip", "install", "--disable-pip-version-check", "--no-warn-script-location", "--no-cache-dir", "--upgrade", "--target", sitePackages, "-r", filepath.Join(appRoot, "requirements.txt"))
	logLine(dataDir, "Python package install: "+tail(out, 6000))
	if err != nil {
		return "", fmt.Errorf("Python application libraries could not be installed: %w", err)
	}
	if _, err := runHidden(pythonExe, appRoot, "-c", "import fastapi, uvicorn, pydantic; print('runtime libraries OK')"); err != nil {
		return "", err
	}
	_ = os.Remove(getPip)
	_ = os.WriteFile(filepath.Join(pythonDir, ".ppa-runtime-ready"), []byte(pythonVersion), 0644)
	if err := os.WriteFile(requirementsMarker, []byte(requirementsHash), 0644); err != nil {
		return "", err
	}
	logLine(dataDir, "Private Python runtime installed")
	return pythonDir, nil
}

func ensureFFmpeg(dataDir, pythonDir, foundFFmpeg, foundFFprobe string) (string, string, error) {
	// Reuse each discovered executable independently. A machine may have
	// FFmpeg but not FFprobe (or vice versa), so only the missing half needs
	// to come from the private FFmpeg package.
	managedBin := filepath.Join(dataDir, "tools", "ffmpeg", "bin")
	managedFFmpeg := filepath.Join(managedBin, "ffmpeg.exe")
	managedFFprobe := filepath.Join(managedBin, "ffprobe.exe")
	if foundFFmpeg == "" && validTool(managedFFmpeg, "ffmpeg") {
		foundFFmpeg = managedFFmpeg
	}
	if foundFFprobe == "" && validTool(managedFFprobe, "ffprobe") {
		foundFFprobe = managedFFprobe
	}
	if foundFFmpeg != "" && foundFFprobe != "" {
		return foundFFmpeg, foundFFprobe, nil
	}

	setState("Installing missing FFmpeg component", "A compatible installation was not found for every required executable; downloading the verified Essentials package", 52)
	zipPath := filepath.Join(dataDir, "downloads", "ffmpeg-release-essentials.zip")
	actual, err := httpDownload(ffmpegZipURL, zipPath, "Downloading FFmpeg Essentials", 52, 76, dataDir)
	if err != nil {
		return "", "", err
	}
	hashText, err := fetchText(ffmpegHashURL)
	if err != nil {
		return "", "", fmt.Errorf("Could not retrieve the FFmpeg publisher SHA-256 file: %w", err)
	}
	re := regexp.MustCompile(`(?i)[a-f0-9]{64}`)
	expected := re.FindString(hashText)
	if expected == "" {
		return "", "", errors.New("The FFmpeg publisher SHA-256 file did not contain a checksum")
	}
	if !strings.EqualFold(actual, expected) {
		return "", "", errors.New("FFmpeg SHA-256 verification failed; downloaded archive rejected")
	}
	stage := filepath.Join(dataDir, "tools", "ffmpeg-stage")
	_ = os.RemoveAll(stage)
	if err := os.MkdirAll(stage, 0755); err != nil {
		return "", "", err
	}
	if err := safeUnzip(zipPath, stage, true); err != nil {
		return "", "", err
	}
	if _, err := os.Stat(filepath.Join(stage, "ffmpeg.exe")); err != nil {
		return "", "", errors.New("The FFmpeg archive did not contain ffmpeg.exe")
	}
	if _, err := os.Stat(filepath.Join(stage, "ffprobe.exe")); err != nil {
		return "", "", errors.New("The FFmpeg archive did not contain ffprobe.exe")
	}
	// Python's official embeddable runtime carries the MSVC runtime DLLs needed
	// by Python itself. Copy any shared MSVC runtime files next to FFmpeg too.
	for _, name := range []string{"vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "concrt140.dll"} {
		src := filepath.Join(pythonDir, name)
		if b, err := os.ReadFile(src); err == nil {
			_ = os.WriteFile(filepath.Join(stage, name), b, 0644)
		}
	}
	if !validTool(filepath.Join(stage, "ffmpeg.exe"), "ffmpeg") {
		return "", "", errors.New("The downloaded FFmpeg executable failed its version test")
	}
	if !validTool(filepath.Join(stage, "ffprobe.exe"), "ffprobe") {
		return "", "", errors.New("The downloaded FFprobe executable failed its version test")
	}
	_ = os.RemoveAll(managedBin)
	if err := os.MkdirAll(filepath.Dir(managedBin), 0755); err != nil {
		return "", "", err
	}
	if err := os.Rename(stage, managedBin); err != nil {
		return "", "", err
	}
	_ = os.Remove(zipPath)
	logLine(dataDir, "FFmpeg package SHA-256 verified: "+actual)
	if foundFFmpeg == "" {
		foundFFmpeg = managedFFmpeg
	}
	if foundFFprobe == "" {
		foundFFprobe = managedFFprobe
	}
	return foundFFmpeg, foundFFprobe, nil
}

func installBundledTools(dataDir string, detected map[string]string) (map[string]string, error) {
	appTools := filepath.Join(dataDir, "app", "tools")
	result := map[string]string{}
	for _, item := range []struct{ key, srcName, folder, output string }{
		{"shaka", "shaka.exe", "shaka", "shaka.exe"},
		{"b2", "b2.exe", "b2", "b2.exe"},
	} {
		if detected[item.key] != "" {
			result[item.key] = detected[item.key]
			continue
		}
		src := filepath.Join(appTools, item.srcName)
		dest := filepath.Join(dataDir, "tools", item.folder, item.output)
		if _, err := os.Stat(src); err != nil {
			return nil, fmt.Errorf("Bundled dependency missing: %s", src)
		}
		if !validTool(dest, item.key) {
			if err := os.MkdirAll(filepath.Dir(dest), 0755); err != nil {
				return nil, err
			}
			if err := copyFile(src, dest); err != nil {
				return nil, err
			}
			if !validTool(dest, item.key) {
				return nil, fmt.Errorf("Bundled %s did not pass its executable check", item.key)
			}
		}
		result[item.key] = dest
		logLine(dataDir, fmt.Sprintf("Using bundled %s at %s because no installed copy was found", item.key, dest))
	}
	return result, nil
}

func ensureSettings(dataDir string, dependencyPaths map[string]string) error {
	settingsPath := filepath.Join(dataDir, "settings.json")
	settings := map[string]any{}
	if b, err := os.ReadFile(settingsPath); err == nil {
		_ = json.Unmarshal(b, &settings)
	}
	defaults := map[string]string{
		"ffmpeg_path":        dependencyPaths["ffmpeg"],
		"ffprobe_path":       dependencyPaths["ffprobe"],
		"shaka_path":         dependencyPaths["shaka"],
		"b2_path":            dependencyPaths["b2"],
		"work_root":          filepath.Join(os.Getenv("USERPROFILE"), "Videos", productName, "Work"),
		"output_root":        filepath.Join(os.Getenv("USERPROFILE"), "Videos", productName, "Output"),
		"tools_install_root": filepath.Join(dataDir, "tools"),
	}
	for k, v := range defaults {
		if strings.TrimSpace(v) == "" {
			continue
		}
		old, _ := settings[k].(string)
		// The discovery pass already validated saved paths. If it found a better
		// working location, update the saved value; otherwise keep user settings.
		if strings.TrimSpace(old) == "" || strings.HasSuffix(k, "_path") {
			settings[k] = v
		}
	}
	b, err := json.MarshalIndent(settings, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(settingsPath, b, 0644)
}

func copyFile(src, dst string) error {
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()
	out, err := os.Create(dst)
	if err != nil {
		return err
	}
	_, cpErr := io.Copy(out, in)
	clErr := out.Close()
	if cpErr != nil {
		return cpErr
	}
	return clErr
}

func freePort() (int, error) {
	l, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return 0, err
	}
	port := l.Addr().(*net.TCPAddr).Port
	l.Close()
	return port, nil
}

func startMediaStudio(dataDir, pythonDir, statusURL string) (string, error) {
	port, err := freePort()
	if err != nil {
		return "", err
	}
	instanceID, err := newInstanceID()
	if err != nil {
		return "", fmt.Errorf("could not create an application instance identifier: %w", err)
	}
	pythonw := filepath.Join(pythonDir, "pythonw.exe")
	if _, err := os.Stat(pythonw); err != nil {
		pythonw = filepath.Join(pythonDir, "python.exe")
	}
	appRoot := filepath.Join(dataDir, "app")
	logFile, err := os.OpenFile(filepath.Join(dataDir, "application-startup.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0644)
	if err != nil {
		return "", err
	}
	cmd := exec.Command(pythonw, filepath.Join(appRoot, "app.py"))
	cmd.Dir = appRoot
	controlURL := strings.TrimRight(statusURL, "/")
	cmd.Env = append(os.Environ(), "PPA_APP_DATA_DIR="+dataDir, fmt.Sprintf("PPA_PORT=%d", port), "PPA_SUPPRESS_BROWSER=1", "PPA_ENFORCE_SINGLE_INSTANCE=1", "PPA_INSTANCE_ID="+instanceID, "PPA_APP_VERSION="+appVersion, "PPA_LAUNCHER_CONTROL_URL="+controlURL, "PPA_LAUNCHER_CONTROL_TOKEN="+launcherControlToken)
	cmd.Stdout, cmd.Stderr = logFile, logFile
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	if err := cmd.Start(); err != nil {
		logFile.Close()
		return "", err
	}
	// All Python descendants inherit this job membership, so closing the EXE
	// cannot orphan python.exe, PowerShell, FFmpeg, Shaka, or B2 processes.
	if job, jobErr := createKillOnCloseJob(); jobErr != nil {
		logLine(dataDir, "WARNING: could not create backend process Job Object: "+jobErr.Error())
	} else if assignErr := assignProcessToJob(job, cmd.Process.Pid); assignErr != nil {
		logLine(dataDir, "WARNING: could not assign backend to process Job Object: "+assignErr.Error())
		_ = syscall.CloseHandle(job)
	} else {
		backendMu.Lock()
		backendJob = job
		backendMu.Unlock()
		logLine(dataDir, "Backend assigned to kill-on-close Windows Job Object")
	}
	appURL := fmt.Sprintf("http://127.0.0.1:%d/", port)
	done := make(chan error, 1)
	backendMu.Lock()
	backendCmd = cmd
	backendDone = done
	backendMu.Unlock()
	go func() {
		waitErr := cmd.Wait()
		_ = logFile.Close()
		done <- waitErr
		close(done)
	}()
	client := &http.Client{Timeout: 2 * time.Second}
	deadline := time.Now().Add(90 * time.Second)
	for time.Now().Before(deadline) {
		resp, requestErr := client.Get(appURL + "health")
		if requestErr == nil {
			var health struct {
				OK         bool   `json:"ok"`
				Version    string `json:"version"`
				InstanceID string `json:"instance_id"`
			}
			decodeErr := json.NewDecoder(resp.Body).Decode(&health)
			resp.Body.Close()
			if resp.StatusCode == 200 && decodeErr == nil && health.OK && health.Version == appVersion && health.InstanceID == instanceID {
				return appURL, nil
			}
			if resp.StatusCode == 200 && decodeErr == nil && health.OK {
				logLine(dataDir, fmt.Sprintf("A different local service answered the startup health check (version=%q). Refusing to attach the desktop window to a stale or unrelated instance.", health.Version))
				closeBackendJob()
				_ = cmd.Process.Kill()
				<-done
				return "", errors.New("A different PressPlayAnime Media Studio instance or local service is already responding. Close the older application window before starting another copy. The new instance was stopped safely.")
			}
		}
		select {
		case waitErr, ok := <-done:
			if !ok || waitErr == nil {
				return "", errors.New("The local Media Studio backend exited before it became ready. Review application-startup.log for details.")
			}
			return "", fmt.Errorf("The local Media Studio backend exited during startup: %w", waitErr)
		default:
		}
		setState("Starting Media Studio", "Starting and verifying the private local web interface", 97)
		time.Sleep(350 * time.Millisecond)
	}
	b, _ := os.ReadFile(filepath.Join(dataDir, "application-startup.log"))
	return "", fmt.Errorf("The local application did not start. %s", tail(string(b), 2400))
}

type dependencySpec struct {
	setting string
	names   []string
	args    [][]string
}

var dependencySpecs = map[string]dependencySpec{
	"ffmpeg":  {setting: "ffmpeg_path", names: []string{"ffmpeg.exe"}, args: [][]string{{"-version"}}},
	"ffprobe": {setting: "ffprobe_path", names: []string{"ffprobe.exe"}, args: [][]string{{"-version"}}},
	"shaka":   {setting: "shaka_path", names: []string{"shaka.exe", "packager.exe", "packager-win-x64.exe"}, args: [][]string{{"--version"}, {"--help"}}},
	"b2":      {setting: "b2_path", names: []string{"b2.exe", "b2-windows.exe"}, args: [][]string{{"--version"}, {"--help"}}},
}

func validTool(path, key string) bool {
	if strings.TrimSpace(path) == "" {
		return false
	}
	info, err := os.Stat(path)
	if err != nil || info.IsDir() {
		return false
	}
	spec, ok := dependencySpecs[key]
	if !ok {
		return false
	}
	for _, args := range spec.args {
		ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
		cmd := exec.CommandContext(ctx, path, args...)
		cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
		_, runErr := cmd.CombinedOutput()
		cancel()
		if runErr == nil {
			return true
		}
	}
	return false
}

func readSavedSettings(dataDir string) map[string]any {
	settings := map[string]any{}
	b, err := os.ReadFile(filepath.Join(dataDir, "settings.json"))
	if err == nil {
		_ = json.Unmarshal(b, &settings)
	}
	return settings
}

func dependencySearchDirs() []string {
	var dirs []string
	add := func(v string) {
		if strings.TrimSpace(v) != "" {
			dirs = append(dirs, os.ExpandEnv(v))
		}
	}
	for _, d := range filepath.SplitList(os.Getenv("PATH")) {
		add(d)
	}
	local := os.Getenv("LOCALAPPDATA")
	roaming := os.Getenv("APPDATA")
	programFiles := os.Getenv("ProgramFiles")
	programFilesX86 := os.Getenv("ProgramFiles(x86)")
	programData := os.Getenv("ProgramData")
	profile := os.Getenv("USERPROFILE")
	windir := os.Getenv("WINDIR")
	for _, d := range []string{
		`C:\ffmpeg\bin`, `C:\tools`, `C:\tools\bin`, `C:\tools\ffmpeg\bin`,
		filepath.Join(programFiles, "FFmpeg", "bin"), filepath.Join(programFilesX86, "FFmpeg", "bin"),
		filepath.Join(programFiles, "Shaka Packager"), filepath.Join(programFiles, "Backblaze"),
		filepath.Join(programFilesX86, "Shaka Packager"), filepath.Join(programFilesX86, "Backblaze"),
		filepath.Join(local, "Programs"), filepath.Join(local, "Microsoft", "WinGet", "Links"),
		filepath.Join(local, "Microsoft", "WinGet", "Packages"), filepath.Join(roaming, "npm"),
		filepath.Join(profile, "scoop", "apps"), filepath.Join(profile, "scoop", "shims"),
		filepath.Join(profile, "bin"), filepath.Join(profile, "tools"),
		filepath.Join(programData, "chocolatey", "bin"), filepath.Join(programData, "chocolatey", "lib"),
		filepath.Join(windir, "System32"),
	} {
		add(d)
	}
	seen := map[string]bool{}
	result := make([]string, 0, len(dirs))
	for _, d := range dirs {
		clean := filepath.Clean(d)
		key := strings.ToLower(clean)
		if clean != "." && !seen[key] {
			seen[key] = true
			result = append(result, clean)
		}
	}
	return result
}

func quickFindTool(key, savedPath string) string {
	spec := dependencySpecs[key]
	candidates := []string{}
	if savedPath != "" {
		candidates = append(candidates, os.ExpandEnv(strings.Trim(savedPath, `"`)))
	}
	for _, name := range spec.names {
		if p, err := exec.LookPath(name); err == nil {
			candidates = append(candidates, p)
		}
	}
	for _, dir := range dependencySearchDirs() {
		for _, name := range spec.names {
			candidates = append(candidates, filepath.Join(dir, name))
		}
	}
	seen := map[string]bool{}
	for _, candidate := range candidates {
		candidate = filepath.Clean(candidate)
		keyPath := strings.ToLower(candidate)
		if seen[keyPath] {
			continue
		}
		seen[keyPath] = true
		if validTool(candidate, key) {
			return candidate
		}
	}
	return ""
}

func fixedDriveRoots() []string {
	kernel32 := syscall.NewLazyDLL("kernel32.dll")
	getDrives := kernel32.NewProc("GetLogicalDrives")
	getType := kernel32.NewProc("GetDriveTypeW")
	mask, _, _ := getDrives.Call()
	var roots []string
	for i := 0; i < 26; i++ {
		if mask&(1<<uint(i)) == 0 {
			continue
		}
		root := fmt.Sprintf("%c:\\", byte('A'+i))
		ptr, err := syscall.UTF16PtrFromString(root)
		if err != nil {
			continue
		}
		driveType, _, _ := getType.Call(uintptr(unsafe.Pointer(ptr)))
		if driveType == 3 {
			roots = append(roots, root)
		} // DRIVE_FIXED only
	}
	return roots
}

func shouldSkipSearchDirectory(path string, depth int) bool {
	if depth > 18 {
		return true
	}
	name := strings.ToLower(filepath.Base(path))
	switch name {
	case "$recycle.bin", "system volume information", "windows", "winsxs", "softwaredistribution",
		"installer", "package cache", "windowsapps", "deliveryoptimization", "temp", "tmp",
		".git", ".svn", "node_modules", "__pycache__", "cache", "caches":
		return true
	}
	return false
}

func scanFixedDrives(dataDir string, missing map[string]bool) map[string]string {
	found := map[string]string{}
	wanted := map[string]string{}
	for key, spec := range dependencySpecs {
		if missing[key] {
			for _, n := range spec.names {
				wanted[strings.ToLower(n)] = key
			}
		}
	}
	roots := fixedDriveRoots()
	for _, root := range roots {
		if len(found) == len(missing) {
			break
		}
		setState("Searching for existing tools", "Scanning local fixed drive "+root+" before downloading missing dependencies", 8)
		logLine(dataDir, "Searching for tools on "+root)
		_ = filepath.WalkDir(root, func(path string, entry fs.DirEntry, walkErr error) error {
			if walkErr != nil {
				return nil
			} // inaccessible folders are skipped, not fatal
			if entry.IsDir() {
				if entry.Type()&os.ModeSymlink != 0 {
					return fs.SkipDir
				}
				if strings.EqualFold(filepath.Clean(path), filepath.Clean(dataDir)) {
					return fs.SkipDir
				}
				rel, _ := filepath.Rel(root, path)
				depth := 0
				if rel != "." {
					depth = strings.Count(rel, string(os.PathSeparator)) + 1
				}
				if path != root && shouldSkipSearchDirectory(path, depth) {
					return fs.SkipDir
				}
				return nil
			}
			key, ok := wanted[strings.ToLower(entry.Name())]
			if !ok || found[key] != "" {
				return nil
			}
			if validTool(path, key) {
				found[key] = path
				logLine(dataDir, "Discovered "+key+" at "+path)
				if len(found) == len(missing) {
					return fs.SkipAll
				}
			}
			return nil
		})
	}
	return found
}

func discoverDependencies(dataDir string) map[string]string {
	settings := readSavedSettings(dataDir)
	result := map[string]string{}
	missing := map[string]bool{}
	for _, key := range []string{"ffmpeg", "ffprobe", "shaka", "b2"} {
		spec := dependencySpecs[key]
		saved, _ := settings[spec.setting].(string)
		path := quickFindTool(key, saved)
		if path != "" {
			result[key] = path
			logLine(dataDir, "Found existing "+key+" at "+path)
		} else {
			missing[key] = true
			logLine(dataDir, "No valid "+key+" executable found in saved settings, PATH, or standard install folders")
		}
	}
	if len(missing) > 0 {
		for key, path := range scanFixedDrives(dataDir, missing) {
			result[key] = path
		}
	}
	for key := range missing {
		if result[key] == "" {
			logLine(dataDir, "No installed "+key+" found; will use bundled copy or install a private copy as appropriate")
		}
	}
	return result
}

type desktopUpdateConfig struct {
	Repository         string `json:"repository"`
	AssetName          string `json:"asset_name"`
	CheckIntervalHours int    `json:"check_interval_hours"`
	Enabled            bool   `json:"enabled"`
}

type githubReleaseResponse struct {
	TagName    string `json:"tag_name"`
	Draft      bool   `json:"draft"`
	Prerelease bool   `json:"prerelease"`
	Assets     []struct {
		Name               string `json:"name"`
		BrowserDownloadURL string `json:"browser_download_url"`
		Digest             string `json:"digest"`
		Size               int64  `json:"size"`
	} `json:"assets"`
}

type updateCheckCache struct {
	LastCheckedAt time.Time `json:"last_checked_at"`
	LatestTag     string    `json:"latest_tag,omitempty"`
}

type pendingDesktopUpdate struct {
	StagedPath     string `json:"staged_path"`
	ExpectedSHA256 string `json:"expected_sha256"`
	Version        string `json:"version"`
}

const maxDesktopUpdateBytes = int64(1024 * 1024 * 1024)

var semanticVersionPattern = regexp.MustCompile(`^v?(\d+)\.(\d+)\.(\d+)$`)
var githubRepositoryPattern = regexp.MustCompile(`^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$`)

func loadDesktopUpdateConfig() (desktopUpdateConfig, error) {
	var config desktopUpdateConfig
	if err := json.Unmarshal(updateConfigJSON, &config); err != nil {
		return config, fmt.Errorf("the embedded update configuration is invalid: %w", err)
	}
	if !config.Enabled || strings.TrimSpace(config.Repository) == "" {
		return config, nil
	}
	config.Repository = strings.TrimSpace(config.Repository)
	if !githubRepositoryPattern.MatchString(config.Repository) {
		return config, errors.New("the configured GitHub repository must use OWNER/REPOSITORY format")
	}
	if strings.TrimSpace(config.AssetName) == "" {
		config.AssetName = "PressPlayAnimeMediaStudio.exe"
	}
	if config.CheckIntervalHours < 1 || config.CheckIntervalHours > 168 {
		config.CheckIntervalHours = 6
	}
	return config, nil
}

func parseSemanticVersion(value string) ([3]uint64, bool) {
	var result [3]uint64
	match := semanticVersionPattern.FindStringSubmatch(strings.TrimSpace(value))
	if len(match) != 4 {
		return result, false
	}
	for i := 0; i < 3; i++ {
		part, err := strconv.ParseUint(match[i+1], 10, 64)
		if err != nil {
			return result, false
		}
		result[i] = part
	}
	return result, true
}

func isNewerSemanticVersion(candidate, current string) bool {
	newVersion, newOK := parseSemanticVersion(candidate)
	oldVersion, oldOK := parseSemanticVersion(current)
	if !newOK || !oldOK {
		return false
	}
	for i := range newVersion {
		if newVersion[i] != oldVersion[i] {
			return newVersion[i] > oldVersion[i]
		}
	}
	return false
}

func readUpdateCheckCache(path string) updateCheckCache {
	var cache updateCheckCache
	data, err := os.ReadFile(path)
	if err == nil {
		_ = json.Unmarshal(data, &cache)
	}
	return cache
}

func writeUpdateCheckCache(path, latestTag string) {
	cache := updateCheckCache{LastCheckedAt: time.Now().UTC(), LatestTag: latestTag}
	data, err := json.MarshalIndent(cache, "", "  ")
	if err != nil {
		return
	}
	tmp := path + ".tmp"
	if os.WriteFile(tmp, data, 0600) == nil {
		_ = os.Rename(tmp, path)
	}
}

func fetchLatestDesktopRelease(repo string) (githubReleaseResponse, error) {
	var release githubReleaseResponse
	endpoint := "https://api.github.com/repos/" + repo + "/releases/latest"
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return release, err
	}
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("X-GitHub-Api-Version", "2026-03-10")
	req.Header.Set("User-Agent", "PressPlayAnime-Media-Studio-AutoUpdater/1.0")
	client := &http.Client{Timeout: 35 * time.Second}
	resp, err := client.Do(req)
	if err != nil {
		return release, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return release, fmt.Errorf("GitHub release check returned HTTP %s", resp.Status)
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 2*1024*1024)).Decode(&release); err != nil {
		return release, fmt.Errorf("could not read the GitHub release information: %w", err)
	}
	if release.Draft || release.Prerelease {
		return release, errors.New("GitHub returned a draft or prerelease; only published stable releases are installed")
	}
	return release, nil
}

func downloadVerifiedDesktopUpdate(asset githubReleaseResponse, targetExe string, dataDir string, onProgress func(downloaded, total int64)) (string, string, error) {
	var selected *struct {
		Name               string `json:"name"`
		BrowserDownloadURL string `json:"browser_download_url"`
		Digest             string `json:"digest"`
		Size               int64  `json:"size"`
	}
	config, err := loadDesktopUpdateConfig()
	if err != nil {
		return "", "", err
	}
	for i := range asset.Assets {
		if asset.Assets[i].Name == config.AssetName {
			selected = &asset.Assets[i]
			break
		}
	}
	if selected == nil {
		return "", "", fmt.Errorf("GitHub release %s does not contain the required Windows asset %q", asset.TagName, config.AssetName)
	}
	parsedURL, err := url.Parse(selected.BrowserDownloadURL)
	if err != nil || parsedURL.Scheme != "https" || !strings.EqualFold(parsedURL.Hostname(), "github.com") || parsedURL.User != nil {
		return "", "", errors.New("the Windows update asset did not provide a valid HTTPS GitHub download URL")
	}
	if selected.Size < 1 || selected.Size > maxDesktopUpdateBytes {
		return "", "", fmt.Errorf("the Windows update asset size is outside the allowed range: %d bytes", selected.Size)
	}
	if !strings.HasPrefix(strings.ToLower(selected.Digest), "sha256:") {
		return "", "", errors.New("GitHub did not publish a SHA-256 asset digest; refusing an unverified application update")
	}
	expectedHash := strings.TrimPrefix(strings.ToLower(selected.Digest), "sha256:")
	if !regexp.MustCompile(`^[a-f0-9]{64}$`).MatchString(expectedHash) {
		return "", "", errors.New("GitHub published a malformed SHA-256 digest for the Windows update")
	}

	exeDir := filepath.Dir(targetExe)
	writeTest, err := os.CreateTemp(exeDir, ".ppa-update-write-test-*")
	if err != nil {
		return "", "", fmt.Errorf("the application folder is not writable, so the update cannot be installed automatically: %w", err)
	}
	writeTestPath := writeTest.Name()
	_ = writeTest.Close()
	_ = os.Remove(writeTestPath)

	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Minute)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, selected.BrowserDownloadURL, nil)
	if err != nil {
		return "", "", err
	}
	req.Header.Set("User-Agent", "PressPlayAnime-Media-Studio-AutoUpdater/1.0")
	client := &http.Client{Timeout: 15 * time.Minute}
	resp, err := client.Do(req)
	if err != nil {
		return "", "", fmt.Errorf("could not download the Windows update: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return "", "", fmt.Errorf("the Windows update download returned HTTP %s", resp.Status)
	}
	if resp.ContentLength > maxDesktopUpdateBytes {
		return "", "", errors.New("the Windows update download exceeds the size limit")
	}

	stageFile, err := os.CreateTemp(exeDir, ".PressPlayAnimeMediaStudio-update-*.exe")
	if err != nil {
		return "", "", fmt.Errorf("could not create a temporary update file next to the application: %w", err)
	}
	tempPath := stageFile.Name()
	keepTemp := false
	defer func() {
		_ = stageFile.Close()
		if !keepTemp {
			_ = os.Remove(tempPath)
		}
	}()
	digest := sha256.New()
	buf := make([]byte, 1024*1024)
	var written int64
	lastProgress := time.Time{}
	for {
		n, readErr := resp.Body.Read(buf)
		if n > 0 {
			if written+int64(n) > maxDesktopUpdateBytes {
				return "", "", errors.New("the Windows update download exceeded the size limit")
			}
			if _, err := stageFile.Write(buf[:n]); err != nil {
				return "", "", fmt.Errorf("could not write the downloaded update: %w", err)
			}
			_, _ = digest.Write(buf[:n])
			written += int64(n)
			if onProgress != nil && (time.Since(lastProgress) > 150*time.Millisecond || written == selected.Size) {
				onProgress(written, selected.Size)
				lastProgress = time.Now()
			}
		}
		if readErr != nil {
			if readErr != io.EOF {
				return "", "", fmt.Errorf("the Windows update download was interrupted: %w", readErr)
			}
			break
		}
	}
	if written == 0 || written > maxDesktopUpdateBytes {
		return "", "", errors.New("the Windows update download was empty or exceeded the size limit")
	}
	if written != selected.Size {
		return "", "", fmt.Errorf("the Windows update size did not match GitHub metadata (downloaded %d, expected %d bytes)", written, selected.Size)
	}
	actualHash := hex.EncodeToString(digest.Sum(nil))
	if !strings.EqualFold(actualHash, expectedHash) {
		return "", "", errors.New("the Windows update failed SHA-256 verification and was rejected")
	}
	if err := stageFile.Sync(); err != nil {
		return "", "", err
	}
	if err := stageFile.Close(); err != nil {
		return "", "", err
	}

	stagedPath := filepath.Join(exeDir, ".PressPlayAnimeMediaStudio.update.exe")
	_ = os.Remove(stagedPath)
	if err := os.Rename(tempPath, stagedPath); err != nil {
		return "", "", fmt.Errorf("could not stage the verified update: %w", err)
	}
	keepTemp = true
	_ = os.Remove(tempPath)
	logLine(dataDir, fmt.Sprintf("Downloaded and SHA-256 verified GitHub release %s (%d bytes)", asset.TagName, written))
	return stagedPath, actualHash, nil
}

func powershellExecutable() string {
	candidate := filepath.Join(os.Getenv("SystemRoot"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
	if _, err := os.Stat(candidate); err == nil {
		return candidate
	}
	return "powershell.exe"
}

func startDesktopUpdateHelper(dataDir, stagedPath, expectedHash string, restartAfterUpdate bool) error {
	targetExe, err := os.Executable()
	if err != nil {
		return err
	}
	helperScript := filepath.Join(dataDir, "app", "scripts", "Apply-Desktop-Update.ps1")
	if _, err := os.Stat(helperScript); err != nil {
		return fmt.Errorf("the embedded update helper is missing (%s): %w", helperScript, err)
	}
	logPath := filepath.Join(dataDir, "update.log")
	cmd := exec.Command(
		powershellExecutable(), "-NoLogo", "-NoProfile", "-NonInteractive", "-STA", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass", "-File", helperScript,
		"-ParentProcessId", strconv.Itoa(os.Getpid()),
		"-TargetExe", targetExe,
		"-StagedExe", stagedPath,
		"-ExpectedSha256", expectedHash,
		"-LogPath", logPath,
		"-RestartAfterUpdate", strconv.FormatBool(restartAfterUpdate),
	)
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	if err := cmd.Start(); err != nil {
		return fmt.Errorf("could not start the safe Windows update helper: %w", err)
	}
	if err := cmd.Process.Release(); err != nil {
		logLine(dataDir, "WARNING: could not release the update helper process handle: "+err.Error())
	}
	return nil
}

func pendingDesktopUpdatePath(dataDir string) string {
	return filepath.Join(dataDir, "pending-update.json")
}

func writePendingDesktopUpdate(dataDir string, update pendingDesktopUpdate) error {
	data, err := json.MarshalIndent(update, "", "  ")
	if err != nil {
		return err
	}
	path := pendingDesktopUpdatePath(dataDir)
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, data, 0600); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// applyPendingDesktopUpdate resumes an update staged by an earlier run whose
// helper was interrupted by Windows shutdown, sign-out, or a forced exit.
func applyPendingDesktopUpdate(dataDir string) bool {
	path := pendingDesktopUpdatePath(dataDir)
	data, err := os.ReadFile(path)
	if err != nil {
		return false
	}
	var pending pendingDesktopUpdate
	if err := json.Unmarshal(data, &pending); err != nil || pending.StagedPath == "" || !regexp.MustCompile(`^[a-fA-F0-9]{64}$`).MatchString(pending.ExpectedSHA256) {
		logLine(dataDir, "Discarding invalid pending update metadata")
		_ = os.Remove(path)
		return false
	}
	if _, err := os.Stat(pending.StagedPath); err != nil {
		logLine(dataDir, "Discarding pending update because its staged executable is missing")
		_ = os.Remove(path)
		_ = os.Remove(filepath.Join(dataDir, "update-check.json"))
		return false
	}
	if err := startDesktopUpdateHelper(dataDir, pending.StagedPath, pending.ExpectedSHA256, true); err != nil {
		logLine(dataDir, "Could not resume pending desktop update: "+err.Error())
		return false
	}
	logLine(dataDir, "Resuming a previously staged desktop update before normal startup")
	return true
}

func checkAndStageDesktopUpdate(dataDir string, startup bool) (bool, error) {
	config, err := loadDesktopUpdateConfig()
	if err != nil {
		setDesktopUpdateState("failed", "The update configuration could not be read", "", 0, false, err.Error())
		return false, err
	}
	if !config.Enabled || config.Repository == "" {
		message := "Automatic updates are not enabled in this build. Release builds must be published by the GitHub Actions release workflow."
		setDesktopUpdateState("disabled", message, "", 100, false, "")
		logLine(dataDir, message)
		return false, nil
	}

	setDesktopUpdateState("checking", "Checking GitHub for the latest stable Windows release…", "", 5, false, "")
	setState("Checking for updates", "Checking GitHub for the latest stable PressPlayAnime Media Studio release", 4)
	logLine(dataDir, "Checking GitHub for a newer stable desktop release before opening the main application")
	release, err := fetchLatestDesktopRelease(config.Repository)
	if err != nil {
		setDesktopUpdateState("failed", "The GitHub update check did not complete. The app will still start normally.", "", 0, false, err.Error())
		return false, err
	}
	cachePath := filepath.Join(dataDir, "update-check.json")
	if !isNewerSemanticVersion(release.TagName, appVersion) {
		writeUpdateCheckCache(cachePath, release.TagName)
		message := fmt.Sprintf("You're up to date. Installed version %s; latest stable release %s.", appVersion, release.TagName)
		setDesktopUpdateState("current", message, release.TagName, 100, false, "")
		logLine(dataDir, fmt.Sprintf("Desktop application is current (installed %s, latest GitHub release %s)", appVersion, release.TagName))
		return false, nil
	}

	logLine(dataDir, fmt.Sprintf("A newer desktop release is available: %s (installed %s)", release.TagName, appVersion))
	targetExe, err := os.Executable()
	if err != nil {
		return false, err
	}
	setDesktopUpdateState("downloading", fmt.Sprintf("Downloading version %s…", release.TagName), release.TagName, 10, false, "")
	setState("Downloading update", fmt.Sprintf("Downloading PressPlayAnime Media Studio %s", release.TagName), 10)
	stagedPath, digest, err := downloadVerifiedDesktopUpdate(release, targetExe, dataDir, func(downloaded, total int64) {
		percent := 10
		if total > 0 {
			percent = 10 + int(float64(downloaded)/float64(total)*68)
		}
		setDesktopUpdateState("downloading", fmt.Sprintf("Downloading version %s… %s of %s", release.TagName, formatBytes(downloaded), formatBytes(total)), release.TagName, percent, false, "")
		setState("Downloading update", fmt.Sprintf("Downloading %s · %s of %s", release.TagName, formatBytes(downloaded), formatBytes(total)), percent)
	})
	if err != nil {
		setDesktopUpdateState("failed", "The update could not be downloaded. The current version will be kept.", release.TagName, 0, false, err.Error())
		return false, err
	}

	setDesktopUpdateState("verifying", "Download complete. Verifying file size and SHA-256…", release.TagName, 84, false, "")
	setState("Verifying update", "Checking the downloaded executable against GitHub's published SHA-256 digest", 84)
	// The download routine has already verified the complete byte count and digest.
	// Persist only the verified staged file, then hand it to the separate installer.
	pending := pendingDesktopUpdate{StagedPath: stagedPath, ExpectedSHA256: digest, Version: release.TagName}
	if err := writePendingDesktopUpdate(dataDir, pending); err != nil {
		_ = os.Remove(stagedPath)
		setDesktopUpdateState("failed", "The verified update could not be prepared for installation.", release.TagName, 0, false, err.Error())
		return false, fmt.Errorf("could not save pending update metadata: %w", err)
	}
	writeUpdateCheckCache(cachePath, release.TagName)
	setDesktopUpdateState("ready", fmt.Sprintf("Version %s is downloaded and verified. Installation will begin when the app closes.", release.TagName), release.TagName, 100, true, "")
	setState("Update ready to install", fmt.Sprintf("Version %s is verified. Preparing the safe Windows installer…", release.TagName), 100)
	logLine(dataDir, fmt.Sprintf("Verified release %s is ready; installation will start after the current launcher closes", release.TagName))

	if startup {
		if err := startDesktopUpdateHelper(dataDir, stagedPath, digest, true); err != nil {
			setDesktopUpdateState("failed", "The update is ready, but the installer could not be started. The current version is still installed.", release.TagName, 100, true, err.Error())
			return false, err
		}
		logLine(dataDir, "Startup update handoff started; the installer will replace the executable and relaunch the updated version")
		return true, nil
	}
	return false, nil
}

func formatBytes(value int64) string {
	if value < 0 {
		value = 0
	}
	const unit = 1024
	if value < unit {
		return fmt.Sprintf("%d B", value)
	}
	div, exp := int64(unit), 0
	for n := value / unit; n >= unit; n /= unit {
		div *= unit
		exp++
	}
	return fmt.Sprintf("%.1f %ciB", float64(value)/float64(div), "KMGTPE"[exp])
}

func startManualDesktopUpdateCheck(dataDir string) error {
	if !desktopUpdateCheckMu.TryLock() {
		return errors.New("an update check is already in progress")
	}
	setDesktopUpdateState("checking", "Checking GitHub for updates…", "", 4, false, "")
	go func() {
		defer desktopUpdateCheckMu.Unlock()
		_, err := checkAndStageDesktopUpdate(dataDir, false)
		if err != nil {
			logLine(dataDir, "Manual desktop update check failed: "+err.Error())
		}
	}()
	return nil
}

func startPendingDesktopUpdateAfterShutdown(dataDir string) {
	data, err := os.ReadFile(pendingDesktopUpdatePath(dataDir))
	if err != nil {
		return
	}
	var pending pendingDesktopUpdate
	if err := json.Unmarshal(data, &pending); err != nil || pending.StagedPath == "" || !regexp.MustCompile(`^[a-fA-F0-9]{64}$`).MatchString(pending.ExpectedSHA256) {
		logLine(dataDir, "Pending desktop update metadata is invalid; not starting the installer")
		return
	}
	if _, err := os.Stat(pending.StagedPath); err != nil {
		logLine(dataDir, "Pending desktop update file is missing; not starting the installer")
		return
	}
	if err := startDesktopUpdateHelper(dataDir, pending.StagedPath, pending.ExpectedSHA256, true); err != nil {
		logLine(dataDir, "Could not start the desktop update installer after shutdown: "+err.Error())
		return
	}
	logLine(dataDir, "Pending verified update installer started after the app closed")
}

func setupAndLaunch(dataDir, statusURL string) (bool, error) {
	state.Lock()
	state.DataDir = dataDir
	state.Unlock()
	logLine(dataDir, "Launcher started; OS="+runtime.GOOS+" arch="+runtime.GOARCH)
	setState("Preparing application files", "Unpacking the encoder, uploader, native desktop host, web interface, and supplied Windows tools", 2)
	if err := extractEmbedded(dataDir); err != nil {
		return false, err
	}
	pickerModule := filepath.Join(dataDir, "app", "windows_picker.py")
	if _, err := os.Stat(pickerModule); err != nil {
		return false, fmt.Errorf("the unified Windows Explorer picker module was not extracted (%s). Rebuild the app after confirming launcher/payload/windows_picker.py exists: %w", pickerModule, err)
	}
	setState("Opening desktop window", "Starting the native Windows WebView2 update and setup screen", 3)
	if err := startDesktopHost(dataDir, statusURL); err != nil {
		return false, err
	}

	// Every launch checks the latest stable release before the main app is opened.
	// If a newer version is found, a separate Windows installer replaces this
	// executable after the launcher exits and immediately relaunches the update.
	updateHandoff, updateErr := checkAndStageDesktopUpdate(dataDir, true)
	if updateErr != nil {
		logLine(dataDir, "Startup update check failed; continuing with the installed version: "+updateErr.Error())
		setState("Continuing startup", "The update check could not finish. The currently installed app will open normally.", 4)
	} else if updateHandoff {
		return true, nil
	}

	// Find usable local copies before downloading or extracting replacements.
	setState("Checking installed dependencies", "Checking saved settings, PATH, common install folders, and local fixed drives before installing missing tools", 4)
	detected := discoverDependencies(dataDir)

	pythonDir, err := ensurePython(dataDir)
	if err != nil {
		return false, err
	}
	ffmpegPath, ffprobePath, err := ensureFFmpeg(dataDir, pythonDir, detected["ffmpeg"], detected["ffprobe"])
	if err != nil {
		return false, err
	}
	detected["ffmpeg"], detected["ffprobe"] = ffmpegPath, ffprobePath

	bundled, err := installBundledTools(dataDir, detected)
	if err != nil {
		return false, err
	}
	detected["shaka"], detected["b2"] = bundled["shaka"], bundled["b2"]

	setState("Saving configuration", "Saving detected or installed executable paths so they are ready next time", 91)
	if err := ensureSettings(dataDir, detected); err != nil {
		return false, err
	}
	setState("Launching Media Studio", "Loading the application inside the native desktop window", 95)
	appURL, err := startMediaStudio(dataDir, pythonDir, statusURL)
	if err != nil {
		return false, err
	}
	state.Lock()
	state.AppURL = appURL
	state.Ready = true
	state.Stage = "Ready"
	state.Detail = "PressPlayAnime Media Studio is ready"
	state.Progress = 100
	state.Unlock()
	logLine(dataDir, "Media Studio loaded in the native desktop window at "+appURL)
	return false, nil
}

func waitForChildExit(done <-chan error, timeout time.Duration) (bool, error) {
	if done == nil {
		return true, nil
	}
	select {
	case err, ok := <-done:
		if !ok {
			return true, nil
		}
		return true, err
	case <-time.After(timeout):
		return false, nil
	}
}

func killWindowsProcessTree(dataDir, label string, cmd *exec.Cmd, done <-chan error, closeJob func(), grace time.Duration) bool {
	if cmd == nil || cmd.Process == nil {
		_, _ = waitForChildExit(done, grace)
		return true
	}
	if stopped, waitErr := waitForChildExit(done, grace); stopped {
		if waitErr != nil {
			logLine(dataDir, label+" exited: "+waitErr.Error())
		}
		return true
	}
	logLine(dataDir, label+" did not exit gracefully; closing its Windows Job Object")
	if closeJob != nil {
		closeJob()
	}
	if stopped, waitErr := waitForChildExit(done, 4*time.Second); stopped {
		if waitErr != nil {
			logLine(dataDir, label+" exited after Job Object cleanup: "+waitErr.Error())
		}
		return true
	}
	// A Job Object may be unavailable on a host that already belongs to a
	// restrictive parent job. Use taskkill against this exact child PID/tree
	// as a fallback; never search for or terminate processes by image name.
	pid := strconv.Itoa(cmd.Process.Pid)
	taskkillCtx, cancelTaskkill := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancelTaskkill()
	taskkill := exec.CommandContext(taskkillCtx, "taskkill.exe", "/PID", pid, "/T", "/F")
	taskkill.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	output, taskErr := taskkill.CombinedOutput()
	if taskErr != nil {
		logLine(dataDir, label+" taskkill fallback reported: "+taskErr.Error()+" "+tail(string(output), 1200))
	} else {
		logLine(dataDir, label+" process tree was terminated with taskkill /T /F")
	}
	if stopped, waitErr := waitForChildExit(done, 6*time.Second); stopped {
		if waitErr != nil {
			logLine(dataDir, label+" exited after process-tree fallback: "+waitErr.Error())
		}
		return true
	}
	logLine(dataDir, label+" parent process still exists; issuing a final targeted process termination")
	_ = cmd.Process.Kill()
	if stopped, waitErr := waitForChildExit(done, 6*time.Second); stopped {
		if waitErr != nil {
			logLine(dataDir, label+" exited after final termination: "+waitErr.Error())
		}
		return true
	}
	logLine(dataDir, "ERROR: "+label+" could not be confirmed stopped; leaving shutdown supervisor alive rather than releasing the single-instance guard")
	return false
}

func main() {
	if updateHelperInProgress() {
		messageBox(productName, "A verified PressPlayAnime update is being installed. Please launch the application again in a few moments.", 0x40)
		return
	}
	if runtime.GOARCH != "amd64" {
		messageBox(productName, "This build is for 64-bit Windows (x64).", 0x10)
		return
	}
	acquired, mutexErr := acquireLauncherInstanceMutex()
	if mutexErr != nil {
		messageBox(productName, "Could not check whether PressPlayAnime Media Studio is already running: "+mutexErr.Error(), 0x10)
		return
	}
	if !acquired {
		messageBox(productName, "PressPlayAnime Media Studio is already running. Check your existing PressPlayAnime desktop window before starting another copy. If that window is closed but the app does not exit, wait for its cleanup and then retry. No unrelated processes have been touched.", 0x40)
		return
	}
	defer closeLauncherInstanceMutex()
	dataDir, err := appDataDirectory()
	if err != nil {
		messageBox(productName, err.Error(), 0x10)
		return
	}
	state.Lock()
	state.DataDir = dataDir
	state.Unlock()
	if applyPendingDesktopUpdate(dataDir) {
		// The helper waits for this process to exit, replaces the executable,
		// and starts the updated launcher. Do not open the old version's UI.
		return
	}
	launcherControlToken, err = newInstanceID()
	if err != nil {
		messageBox(productName, "Could not create a private update-control token: "+err.Error(), 0x10)
		return
	}
	statusURL, err := startStatusServer(dataDir, launcherControlToken)
	if err != nil {
		messageBox(productName, "Could not start the local setup page: "+err.Error(), 0x10)
		return
	}
	updateHandoff, setupErr := setupAndLaunch(dataDir, statusURL)
	if updateHandoff {
		// The visible Windows installer waits for this launcher to exit, replaces
		// the executable, then starts the newly installed version.
		return
	}
	if err := setupErr; err != nil {
		logLine(dataDir, "SETUP ERROR: "+err.Error())
		setError(err)
		// Keep setup errors visible in the native window. If the WebView failed
		// before opening (for example, WebView2 Runtime is missing), show a
		// native error dialog instead of waiting for a window that does not exist.
		desktopMu.Lock()
		windowDone := desktopDone
		desktopMu.Unlock()
		windowUnavailable := windowDone == nil
		if windowDone != nil {
			select {
			case <-windowDone:
				windowUnavailable = true
			default:
			}
		}
		if windowUnavailable {
			messageBox(productName, err.Error()+"\n\nThe native window requires the Microsoft Edge WebView2 Evergreen Runtime. Install it from https://developer.microsoft.com/microsoft-edge/webview2/ if it is missing.\n\nReview desktop-host.log, desktop-host-python.log, and bootstrap.log in the application data folder.", 0x10)
		} else {
			time.Sleep(25 * time.Second)
		}
		backendMu.Lock()
		cmd, done := backendCmd, backendDone
		backendMu.Unlock()
		if done != nil {
			if stopped, waitErr := waitForChildExit(done, 3*time.Second); stopped {
				if waitErr != nil {
					logLine(dataDir, "Backend exited after startup failure: "+waitErr.Error())
				}
			} else {
				_ = killWindowsProcessTree(dataDir, "Media Studio backend after startup failure", cmd, done, closeBackendJob, 1*time.Second)
			}
		}
		desktopMu.Lock()
		hostCmd, hostDone := desktopCmd, desktopDone
		desktopMu.Unlock()
		if hostDone != nil {
			if stopped, hostErr := waitForChildExit(hostDone, 3*time.Second); stopped {
				if hostErr != nil {
					logLine(dataDir, "Native host exited after startup failure: "+hostErr.Error())
				}
			} else {
				_ = killWindowsProcessTree(dataDir, "Native desktop host after startup failure", hostCmd, hostDone, closeDesktopJob, 1*time.Second)
			}
		}
		closeBackendJob()
		closeDesktopJob()
		return
	}

	// Keep the native shutdown page visible until the backend reports that its
	// managed child processes have stopped. The backend/host are supervised
	// independently so an unavailable Job Object cannot leave this launcher
	// waiting forever and holding the singleton mutex.
	backendMu.Lock()
	backendCmdSnapshot, done := backendCmd, backendDone
	backendMu.Unlock()
	desktopMu.Lock()
	desktopCmdSnapshot, windowDone := desktopCmd, desktopDone
	desktopMu.Unlock()
	allChildrenStopped := true
	if done != nil && windowDone != nil {
		select {
		case waitErr, ok := <-done:
			if ok && waitErr != nil {
				logLine(dataDir, "Media Studio backend exited: "+waitErr.Error())
			}
			// Give the shutdown page/native host a moment to acknowledge the
			// completed process cleanup and close itself gracefully.
			if stopped, hostErr := waitForChildExit(windowDone, 6*time.Second); stopped {
				if hostErr != nil {
					logLine(dataDir, "Native desktop host exited: "+hostErr.Error())
				}
			} else {
				logLine(dataDir, "Native host did not close after backend completion; forcing only its own process tree")
				allChildrenStopped = killWindowsProcessTree(dataDir, "Native desktop host", desktopCmdSnapshot, windowDone, closeDesktopJob, 2*time.Second) && allChildrenStopped
			}
		case hostErr, ok := <-windowDone:
			if ok && hostErr != nil {
				logLine(dataDir, "Native desktop window exited unexpectedly: "+hostErr.Error())
			} else {
				logLine(dataDir, "Native desktop window closed; waiting for backend cleanup")
			}
			if stopped, backendErr := waitForChildExit(done, 12*time.Second); stopped {
				if backendErr != nil {
					logLine(dataDir, "Media Studio backend exited after the native window closed: "+backendErr.Error())
				}
			} else {
				logLine(dataDir, "Backend exceeded graceful shutdown window; forcing its owned process tree")
				allChildrenStopped = killWindowsProcessTree(dataDir, "Media Studio backend", backendCmdSnapshot, done, closeBackendJob, 2*time.Second) && allChildrenStopped
			}
		}
	} else if done != nil {
		if stopped, backendErr := waitForChildExit(done, 12*time.Second); stopped {
			if backendErr != nil {
				logLine(dataDir, "Media Studio backend exited: "+backendErr.Error())
			}
		} else {
			allChildrenStopped = killWindowsProcessTree(dataDir, "Media Studio backend", backendCmdSnapshot, done, closeBackendJob, 2*time.Second) && allChildrenStopped
		}
	} else if windowDone != nil {
		if stopped, hostErr := waitForChildExit(windowDone, 6*time.Second); stopped {
			if hostErr != nil {
				logLine(dataDir, "Native desktop host exited: "+hostErr.Error())
			}
		} else {
			allChildrenStopped = killWindowsProcessTree(dataDir, "Native desktop host", desktopCmdSnapshot, windowDone, closeDesktopJob, 2*time.Second) && allChildrenStopped
		}
	}
	closeBackendJob()
	closeDesktopJob()
	if !allChildrenStopped {
		messageBox(productName, "PressPlayAnime Media Studio could not confirm that every managed process has stopped. The update was not installed. Review application-startup.log and update.log in the application data folder before reopening.", 0x10)
		return
	}

	startPendingDesktopUpdateAfterShutdown(dataDir)
}
