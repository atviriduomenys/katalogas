// Polls the Manifest job of a version and updates the status page in place, then goes to `next` (spec 6.5).
(function () {
    const POLL_INTERVAL_MS = 3000;
    const root = document.getElementById('manifest-status');
    if (!root || root.dataset.failed === 'true') return;

    const running = document.getElementById('manifest-status-running');
    const failed = document.getElementById('manifest-status-failed');
    const label = document.getElementById('manifest-state-label');
    const elapsed = document.getElementById('manifest-elapsed');
    const bar = document.getElementById('manifest-progress');
    const waiting = document.getElementById('manifest-waiting');
    const error = document.getElementById('manifest-error');

    function formatElapsed(seconds) {
        if (seconds < 60) return `${seconds} s`;
        return `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
    }

    function show(data) {
        running.hidden = data.is_failed;
        failed.hidden = !data.is_failed;
        label.textContent = data.state_label;
        elapsed.textContent = data.seconds_in_state == null ? '' : `(${formatElapsed(data.seconds_in_state)})`;
        bar.hidden = data.progress == null;
        bar.value = data.progress || 0;
        waiting.hidden = !data.waiting;
        error.textContent = data.error || '';
    }

    function poll() {
        fetch(root.dataset.stateUrl, {
            headers: { Accept: 'application/json' },
            credentials: 'same-origin',
            cache: 'no-store',
        })
            .then(response => {
                if (!response.ok) throw new Error(`HTTP ${response.status}`);
                return response.json();
            })
            .then(data => {
                if (data.ready) {
                    window.location.replace(data.next_url);
                    return;
                }
                show(data);
                if (!data.is_failed) setTimeout(poll, POLL_INTERVAL_MS);
            })
            .catch(() => setTimeout(poll, POLL_INTERVAL_MS));
    }

    setTimeout(poll, POLL_INTERVAL_MS);
})();
