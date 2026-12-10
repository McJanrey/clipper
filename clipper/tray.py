"""Windows tray icon with no extra packages (ctypes + Shell_NotifyIconW).
Left click / double click = on_open. Right click = menu: Open Clipper / Quit.
Runs its own message loop on a daemon thread, so it never touches the pywebview GUI thread."""
import ctypes
import threading
from ctypes import wintypes as W

if not hasattr(W, "LRESULT"):
    W.LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(W.LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)

WM_USER, WM_COMMAND, WM_DESTROY = 0x0400, 0x0111, 0x0002
WM_LBUTTONUP, WM_LBUTTONDBLCLK, WM_RBUTTONUP = 0x0202, 0x0203, 0x0205
TRAY_MSG = WM_USER + 20
NIM_ADD, NIM_DELETE = 0, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4
ID_OPEN, ID_QUIT = 1001, 1002


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", W.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", W.HINSTANCE), ("hIcon", W.HICON), ("hCursor", W.HANDLE), ("hbrBackground", W.HBRUSH),
                ("lpszMenuName", W.LPCWSTR), ("lpszClassName", W.LPCWSTR)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", W.DWORD), ("hWnd", W.HWND), ("uID", W.UINT), ("uFlags", W.UINT),
                ("uCallbackMessage", W.UINT), ("hIcon", W.HICON), ("szTip", W.WCHAR * 128)]


class Tray:
    def __init__(self, tip, icon_path, on_open, on_quit):
        self.tip, self.icon_path, self.on_open, self.on_quit = tip, icon_path, on_open, on_quit
        self.hwnd = None

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="tray").start()

    def stop(self):
        if self.hwnd:
            ctypes.windll.user32.PostMessageW(self.hwnd, WM_DESTROY, 0, 0)

    def _proc(self, hwnd, msg, wp, lp):
        u = ctypes.windll.user32
        if msg == TRAY_MSG:
            if lp in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self.on_open()
            elif lp == WM_RBUTTONUP:
                self._menu(hwnd)
            return 0
        if msg == WM_COMMAND:
            if (wp & 0xFFFF) == ID_OPEN:
                self.on_open()
            elif (wp & 0xFFFF) == ID_QUIT:
                self._remove()
                self.on_quit()
            return 0
        if msg == WM_DESTROY:
            self._remove()
            u.PostQuitMessage(0)
            return 0
        return u.DefWindowProcW(hwnd, msg, wp, lp)

    def _menu(self, hwnd):
        u = ctypes.windll.user32
        m = u.CreatePopupMenu()
        u.AppendMenuW(m, 0, ID_OPEN, "Open Clipper")
        u.AppendMenuW(m, 0, ID_QUIT, "Quit Clipper")
        pt = W.POINT()
        u.GetCursorPos(ctypes.byref(pt))
        u.SetForegroundWindow(hwnd)  # without this the menu never closes on an outside click
        u.TrackPopupMenu(m, 0, pt.x, pt.y, 0, hwnd, None)
        u.DestroyMenu(m)

    def _nid(self):
        n = NOTIFYICONDATAW()
        n.cbSize, n.hWnd, n.uID = ctypes.sizeof(NOTIFYICONDATAW), self.hwnd, 1
        return n

    def _remove(self):
        ctypes.windll.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid()))

    def _run(self):
        u, k = ctypes.windll.user32, ctypes.windll.kernel32
        u.DefWindowProcW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
        u.DefWindowProcW.restype = W.LRESULT
        u.CreateWindowExW.restype = W.HWND
        u.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID]
        u.LoadImageW.restype = W.HANDLE
        u.LoadImageW.argtypes = [W.HINSTANCE, W.LPCWSTR, W.UINT, ctypes.c_int, ctypes.c_int, W.UINT]
        u.TrackPopupMenu.argtypes = [W.HMENU, W.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, W.HWND, W.LPVOID]
        u.AppendMenuW.argtypes = [W.HMENU, W.UINT, ctypes.c_size_t, W.LPCWSTR]
        u.CreatePopupMenu.restype = W.HMENU
        u.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
        self._wndproc = WNDPROC(self._proc)  # keep a reference: a collected callback crashes the process
        hinst = k.GetModuleHandleW(None)
        wc = WNDCLASSW(lpfnWndProc=self._wndproc, hInstance=hinst, lpszClassName="ClipperTray")
        u.RegisterClassW(ctypes.byref(wc))
        self.hwnd = u.CreateWindowExW(0, "ClipperTray", "ClipperTray", 0, 0, 0, 0, 0, None, None, hinst, None)
        n = self._nid()
        n.uFlags, n.uCallbackMessage, n.szTip = NIF_MESSAGE | NIF_ICON | NIF_TIP, TRAY_MSG, self.tip[:127]
        n.hIcon = u.LoadImageW(None, self.icon_path, 1, 0, 0, 0x10 | 0x40)  # IMAGE_ICON, LR_LOADFROMFILE|LR_DEFAULTSIZE
        ctypes.windll.shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(n))
        msg = W.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))
