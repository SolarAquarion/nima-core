#!/usr/bin/env python3
"""
NIMA API Health Monitor
=======================
Production-grade monitoring for the NIMA memory API.

Features:
- Health polling with configurable interval
- Automatic restart on failure
- Telegram alerts on state changes
- Prometheus-compatible metrics export
- JSON log output for observability

Usage:
    python3 nima_monitor.py --daemon
    python3 nima_monitor.py --check-once
    python3 nima_monitor.py --metrics

Author: Lilu
"""

import argparse
import json
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Dict, Any
import urllib.request
import urllib.error

# Configuration
DEFAULT_API_URL = "http://127.0.0.1:8766/health"
DEFAULT_INTERVAL = 30  # seconds
DEFAULT_TIMEOUT = 5    # seconds
LAUNCHD_SERVICE = "ai.lilu.nima-api"
LOG_DIR = Path.home() / ".nima" / "logs"
METRICS_FILE = LOG_DIR / "nima_metrics.json"
STATE_FILE = LOG_DIR / ".nima_monitor_state"

# Telegram config (from environment or Doppler)
TELEGRAM_BOT_TOKEN = os.environ.get("NIMA_MONITOR_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("NIMA_MONITOR_CHAT_ID")


@dataclass
class HealthCheck:
    timestamp: str
    healthy: bool
    response_time_ms: float
    error: Optional[str] = None
    restart_attempted: bool = False
    consecutive_failures: int = 0


class NimaMonitor:
    def __init__(self, api_url: str = DEFAULT_API_URL, interval: int = DEFAULT_INTERVAL):
        self.api_url = api_url
        self.interval = interval
        self.last_state = self._load_state()
        self.consecutive_failures = self.last_state.get("consecutive_failures", 0)
        self._setup_logging()
        
    def _setup_logging(self):
        """Configure structured logging."""
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        log_file = LOG_DIR / "nima_monitor.log"
        
        logging.basicConfig(
            level=logging.INFO,
            format='%(asctime)s [nima-monitor] %(levelname)s %(message)s',
            handlers=[
                logging.FileHandler(log_file),
                logging.StreamHandler(sys.stdout)
            ]
        )
        self.logger = logging.getLogger("nima.monitor")
        
    def _load_state(self) -> Dict[str, Any]:
        """Load previous monitor state."""
        if STATE_FILE.exists():
            try:
                return json.loads(STATE_FILE.read_text())
            except Exception:
                pass
        return {"consecutive_failures": 0, "last_healthy": None}
    
    def _save_state(self):
        """Persist monitor state."""
        try:
            state = {
                "consecutive_failures": self.consecutive_failures,
                "last_healthy": datetime.now(timezone.utc).isoformat() if self.consecutive_failures == 0 else self.last_state.get("last_healthy")
            }
            STATE_FILE.write_text(json.dumps(state))
            self.last_state = state
        except Exception as e:
            self.logger.warning(f"Failed to save state: {e}")
    
    def check_health(self) -> HealthCheck:
        """Perform health check against NIMA API."""
        start = time.time()
        timestamp = datetime.now(timezone.utc).isoformat()
        
        try:
            req = urllib.request.Request(
                self.api_url,
                method='GET',
                headers={'Accept': 'application/json'}
            )
            with urllib.request.urlopen(req, timeout=DEFAULT_TIMEOUT) as resp:
                _ = resp.read()
                elapsed_ms = (time.time() - start) * 1000
                
                self.consecutive_failures = 0
                return HealthCheck(
                    timestamp=timestamp,
                    healthy=True,
                    response_time_ms=elapsed_ms,
                    consecutive_failures=0
                )
                
        except urllib.error.URLError as e:
            elapsed_ms = (time.time() - start) * 1000
            self.consecutive_failures += 1
            return HealthCheck(
                timestamp=timestamp,
                healthy=False,
                response_time_ms=elapsed_ms,
                error=f"Connection failed: {e.reason}",
                consecutive_failures=self.consecutive_failures
            )
        except Exception as e:
            elapsed_ms = (time.time() - start) * 1000
            self.consecutive_failures += 1
            return HealthCheck(
                timestamp=timestamp,
                healthy=False,
                response_time_ms=elapsed_ms,
                error=f"Unexpected error: {e}",
                consecutive_failures=self.consecutive_failures
            )
    
    def restart_service(self) -> bool:
        """Attempt to restart the launchd service.

        PR #260 review (coderabbit critical): use check=False on the
        stop call so an already-stopped service doesn't raise
        CalledProcessError and short-circuit the restart entirely.
        Stop is best-effort — the start call below is what actually
        matters, and `launchctl list` after start tells us whether
        the service came up.
        """
        try:
            self.logger.warning(f"Attempting restart of {LAUNCHD_SERVICE}")
            subprocess.run(
                ["launchctl", "stop", LAUNCHD_SERVICE],
                check=False,  # service may already be down; not an error
                capture_output=True,
                timeout=10
            )
            time.sleep(2)
            subprocess.run(
                ["launchctl", "start", LAUNCHD_SERVICE],
                check=True,
                capture_output=True,
                timeout=10
            )
            time.sleep(3)  # Wait for startup
            
            # Verify restart worked
            result = subprocess.run(
                ["launchctl", "list", LAUNCHD_SERVICE],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                self.logger.info(f"Successfully restarted {LAUNCHD_SERVICE}")
                return True
            else:
                self.logger.error(f"Service not found after restart attempt")
                return False
                
        except subprocess.TimeoutExpired:
            self.logger.error("Restart command timed out")
            return False
        except subprocess.CalledProcessError as e:
            self.logger.error(f"Restart failed: {e.stderr}")
            return False
        except Exception as e:
            self.logger.error(f"Restart error: {e}")
            return False
    
    def send_alert(
        self,
        check: HealthCheck,
        is_recovery: bool = False,
        recovered_after: Optional[int] = None,
    ):
        """Send Telegram alert on state changes.

        PR #260 review (coderabbit minor): `check_health()` resets
        `consecutive_failures` to 0 when the service is healthy
        again, so a recovery alert that reads from `check.consecutive_failures`
        always reports "0 failures". Accept an explicit
        `recovered_after` parameter from the caller (which captures
        the failure count BEFORE the recovery health check) so the
        alert text reflects the actual outage length.
        """
        if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
            self.logger.warning("Telegram alerting not fully configured, skipping alert")
            return

        try:
            if is_recovery:
                failures = (
                    recovered_after
                    if recovered_after is not None
                    else check.consecutive_failures
                )
                message = (
                    f"✅ NIMA API RECOVERED\n\n"
                    f"Service is healthy again after {failures} failures.\n"
                    f"Response time: {check.response_time_ms:.1f}ms"
                )
            else:
                message = f"🚨 NIMA API DOWN\n\nConsecutive failures: {check.consecutive_failures}\nError: {check.error}\nTime: {check.timestamp}"
            
            # Use telegram bot API
            import urllib.parse
            url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
            data = urllib.parse.urlencode({
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
                "parse_mode": "HTML"
            }).encode()
            
            req = urllib.request.Request(url, data=data, method='POST')
            with urllib.request.urlopen(req, timeout=10) as resp:
                self.logger.info(f"Alert sent: {'recovery' if is_recovery else 'failure'}")
                
        except Exception as e:
            self.logger.error(f"Failed to send alert: {e}")
    
    def export_metrics(self, check: HealthCheck):
        """Export Prometheus-style metrics."""
        metrics = {
            "timestamp": check.timestamp,
            "nima_api_healthy": 1 if check.healthy else 0,
            "nima_api_response_time_ms": check.response_time_ms,
            "nima_api_consecutive_failures": check.consecutive_failures,
        }
        try:
            METRICS_FILE.write_text(json.dumps(metrics))
        except Exception as e:
            self.logger.warning(f"Failed to export metrics: {e}")
    
    def run_check(self) -> HealthCheck:
        """Run single health check with restart logic.

        PR #260 review (coderabbit critical + minor):
        - Capture `failures_before_restart` before re-checking, so
          recovery alerts reflect the real outage length instead of
          the post-recovery zeroed count.
        - When `restart_ok=True` (subprocess succeeded) but the
          follow-up health check still shows the service as
          unhealthy, send a failure alert. Previously this case
          fell through silently — restart returned True, recovery
          check failed, and no alert ever fired. The user would
          have no idea their service was down.
        """
        check = self.check_health()

        if not check.healthy:
            self.logger.warning(
                f"Health check failed ({check.consecutive_failures} consecutive): {check.error}"
            )

            # Attempt restart on first failure and every 5 thereafter
            if check.consecutive_failures == 1 or check.consecutive_failures % 5 == 0:
                # Capture the failure count BEFORE restart_service +
                # re-check, since check_health() will zero
                # consecutive_failures on success.
                failures_before_restart = check.consecutive_failures
                restart_ok = self.restart_service()
                check.restart_attempted = True

                if restart_ok:
                    time.sleep(2)
                    check = self.check_health()
                    if check.healthy:
                        self.logger.info("Service recovered after restart")
                        self.send_alert(
                            check,
                            is_recovery=True,
                            recovered_after=failures_before_restart,
                        )
                    else:
                        # Silent-failure path: restart subprocess
                        # exited 0 but the service still isn't
                        # responding to /health. Alert so the user
                        # knows automatic recovery failed.
                        self.logger.error(
                            "Restart subprocess succeeded but health "
                            "check still failing — service did not "
                            "recover"
                        )
                        self.send_alert(check)
                else:
                    self.logger.error("Restart failed, service remains down")
                    self.send_alert(check)
            else:
                # Just log, don't spam alerts on every failure
                pass
        else:
            if self.last_state.get("consecutive_failures", 0) > 0:
                # Recovery without a restart attempt — the previous
                # state had failures but this check came back healthy
                # on its own. Pass the persisted failure count so the
                # alert reflects the outage length.
                prior_failures = self.last_state.get("consecutive_failures", 0)
                self.logger.info(f"Service healthy, response time: {check.response_time_ms:.1f}ms")
                self.send_alert(
                    check,
                    is_recovery=True,
                    recovered_after=prior_failures,
                )
            else:
                self.logger.debug(f"Health check OK: {check.response_time_ms:.1f}ms")

        self._save_state()
        self.export_metrics(check)
        return check
    
    def run_daemon(self):
        """Run continuous monitoring loop."""
        self.logger.info(f"Starting NIMA API monitor (interval: {self.interval}s)")
        
        while True:
            try:
                self.run_check()
            except Exception as e:
                self.logger.error(f"Monitor loop error: {e}")
            
            time.sleep(self.interval)
    
    def run_once(self) -> bool:
        """Run single check and return health status."""
        check = self.run_check()
        return check.healthy


def main():
    parser = argparse.ArgumentParser(description="NIMA API Health Monitor")
    parser.add_argument("--daemon", action="store_true", help="Run continuous monitoring")
    parser.add_argument("--check-once", action="store_true", help="Run single check and exit")
    parser.add_argument("--interval", type=int, default=DEFAULT_INTERVAL, help=f"Check interval in seconds (default: {DEFAULT_INTERVAL})")
    parser.add_argument("--metrics", action="store_true", help="Export current metrics and exit")
    args = parser.parse_args()

    # PR #260 review (coderabbit minor): reject non-positive
    # intervals at the CLI boundary. --interval -1 used to crash
    # the daemon mid-loop; --interval 0 turned it into a tight
    # loop hammering the health endpoint. Fail fast at parse time
    # with a clear error.
    if args.interval <= 0:
        parser.error("--interval must be a positive integer (seconds between checks)")

    monitor = NimaMonitor(interval=args.interval)
    
    if args.metrics:
        if METRICS_FILE.exists():
            print(METRICS_FILE.read_text())
        else:
            print("{}");
        sys.exit(0)
    
    if args.daemon:
        monitor.run_daemon()
    elif args.check_once:
        healthy = monitor.run_once()
        sys.exit(0 if healthy else 1)
    else:
        # Default: single check with output
        check = monitor.run_check()
        print(json.dumps(asdict(check), indent=2))
        sys.exit(0 if check.healthy else 1)


if __name__ == "__main__":
    main()
