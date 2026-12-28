# pc3_lab

University lab project: browser-delivered remote access with hidden DLL injection into `explorer.exe`, split-channel smooth control, persistence, and VPS relay for cross-network operation.

## Components

- `relay/`      — Go TCP + HTTP relay (Windows + Linux builds).
- `rat/`        — Go DLL injected into `explorer.exe` (screen + input + clipboard + module hiding).
- `loader/`     — Go loader. Downloads DLL, injects into `explorer.exe`, sets persistence.
- `controller/` — Python Tkinter controller. Prebuilt Windows exe in Releases.

## Quick start (any network)

1. Relay runs on a VPS (port 8080 = file download, 9000 = pairing).
2. Controller (any Windows PC):
pc3_ctrl.exe <VPS_IP> 9000
3. Target (any network, browser):
http://<VPS_IP>:8080/dl?c=CODE

## Architecture

- Pairing via 6-character session code.
- Two TCP channels per session: screen (RAT→Controller) and control (Controller→RAT). Screen lag never blocks mouse/keyboard.
- Persistence on target: HKCU Run key, Startup `.vbs`, user Scheduled Task every 1 min.
- Runs inside `explorer.exe` — no visible process; PEB module list unlinked.
- Input attached to current input desktop (kiosk / full-screen); PrintWindow fallback for hardware-accelerated full-screen.
- Target only makes outbound connections to the VPS.

## Scope limits

- UAC secure desktop input requires kernel/SYSTEM — out of scope for user mode.
- Kernel anti-cheat (Vanguard / EAC / BattlEye) operates at ring 0 — not bypassable from user mode.
- Defender first-install can flag a fresh unsigned binary. Demo requires exclusion for `%TEMP%\pc3` or real-time protection off once.