// Windows monitor probe used to distinguish a real secondary-display test
// from a single-screen simulation. It is read-only and best-effort.
import { spawn } from 'node:child_process';
import { platform } from 'node:os';

function runPowerShell(script, timeoutMs = 6000) {
  return new Promise((resolve) => {
    if (platform() !== 'win32') {
      resolve({ ok: false, reason: 'not-windows' });
      return;
    }
    const child = spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', script], {
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe']
    });
    let out = '';
    let err = '';
    const timer = setTimeout(() => {
      try { child.kill(); } catch { /* ignore */ }
      resolve({ ok: false, reason: 'timeout' });
    }, timeoutMs);
    child.stdout.on('data', (chunk) => { out += chunk.toString('utf8'); });
    child.stderr.on('data', (chunk) => { err += chunk.toString('utf8'); });
    child.on('exit', (code) => {
      clearTimeout(timer);
      if (code !== 0) {
        resolve({ ok: false, reason: `exit ${code}: ${err.slice(0, 200)}` });
        return;
      }
      try {
        const parsed = JSON.parse(out.trim() || '[]');
        resolve({ ok: true, monitors: Array.isArray(parsed) ? parsed : [parsed] });
      } catch (e) {
        resolve({ ok: false, reason: `parse: ${e.message}` });
      }
    });
  });
}

const SCRIPT = [
  'Add-Type -AssemblyName System.Windows.Forms;',
  '$rows = [System.Windows.Forms.Screen]::AllScreens | ForEach-Object {',
  '  [pscustomobject]@{',
  '    device=$_.DeviceName; primary=$_.Primary;',
  '    x=$_.Bounds.X; y=$_.Bounds.Y; width=$_.Bounds.Width; height=$_.Bounds.Height;',
  '    workX=$_.WorkingArea.X; workY=$_.WorkingArea.Y; workWidth=$_.WorkingArea.Width; workHeight=$_.WorkingArea.Height',
  '  }',
  '};',
  'ConvertTo-Json -InputObject @($rows) -Compress'
].join(' ');

export async function probeMonitors(options = {}) {
  const override = options.override || process.env.AGENTHUB_BROWSER_MONITORS_OVERRIDE;
  if (override) {
    try {
      const parsed = JSON.parse(override);
      if (Array.isArray(parsed)) return { ok: true, source: 'override', monitors: parsed };
    } catch { /* fall through to live probe */ }
  }
  const result = await runPowerShell(SCRIPT);
  if (!result.ok) return { ok: false, source: 'probe', reason: result.reason, monitors: [] };
  const monitors = result.monitors.map((m, index) => ({
    index,
    device: m.device,
    primary: m.primary === true,
    bounds: {
      x: Number(m.x),
      y: Number(m.y),
      width: Number(m.width),
      height: Number(m.height)
    },
    workArea: {
      x: Number(m.workX),
      y: Number(m.workY),
      width: Number(m.workWidth),
      height: Number(m.workHeight)
    }
  })).sort((a, b) => a.index - b.index);
  return { ok: true, source: 'live', monitors };
}

function intersects(a, b) {
  return a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
}

export function classifyPlacement(bounds, monitorInfo) {
  const monitors = (monitorInfo && monitorInfo.monitors) || [];
  const count = monitors.length;
  const rect = {
    x: Number(bounds.x ?? bounds.left),
    y: Number(bounds.y ?? bounds.top),
    width: Number(bounds.width),
    height: Number(bounds.height)
  };
  let onSecondary = null;
  let onPrimary = null;
  for (const monitor of monitors) {
    if (!intersects(rect, monitor.bounds)) continue;
    if (monitor.primary) onPrimary = monitor;
    else onSecondary = monitor;
  }
  let mode;
  let placedOn;
  if (count >= 2) {
    if (onSecondary) {
      mode = 'real_dual_verified';
      placedOn = `secondary:${onSecondary.index}`;
    } else if (onPrimary) {
      mode = 'real_dual_available_not_used';
      placedOn = `primary:${onPrimary.index}`;
    } else {
      mode = 'real_dual_offscreen';
      placedOn = 'offscreen';
    }
  } else {
    mode = 'single_screen_simulated';
    placedOn = onPrimary ? `primary:${onPrimary.index}` : 'offscreen';
  }
  return {
    monitorCount: count,
    monitorSource: monitorInfo?.source || 'unknown',
    mode,
    placedOn,
    simulated: count < 2
  };
}
