(function(global) {
  var DEFAULT_IDLE_MS = 3 * 60 * 1000;
  var DEFAULT_TICK_MS = 15000;
  var DEFAULT_PROBE_COOLDOWN_MS = 90 * 1000;

  function createLiveTurnWatchdog(options) {
    var opts = options || {};
    var idleMs = typeof opts.idleMs === 'number' ? opts.idleMs : DEFAULT_IDLE_MS;
    var tickMs = typeof opts.tickMs === 'number' ? opts.tickMs : DEFAULT_TICK_MS;
    var probeCooldownMs = typeof opts.probeCooldownMs === 'number' ? opts.probeCooldownMs : DEFAULT_PROBE_COOLDOWN_MS;
    var now = typeof opts.now === 'function' ? opts.now : function() { return Date.now(); };
    var onProbe = typeof opts.onProbe === 'function' ? opts.onProbe : function() {};

    var timer = null;
    var busy = false;
    var lastActivityAt = 0;
    var lastProbeAt = 0;
    var liveTurnState = {
      pending: null,
      turnActive: false,
      hasLiveStream: false,
    };

    function stopTimer() {
      if (!timer) return;
      clearInterval(timer);
      timer = null;
    }

    function markActivity() {
      lastActivityAt = now();
    }

    function tick() {
      if (!busy) {
        stopTimer();
        return;
      }
      if (!lastActivityAt) {
        markActivity();
        return;
      }
      if (liveTurnState.pending === 'pending_tool') {
        return;
      }
      var current = now();
      if (current - lastActivityAt < idleMs) {
        return;
      }
      if (current - lastProbeAt < probeCooldownMs) {
        return;
      }
      lastProbeAt = current;
      onProbe({
        pending: liveTurnState.pending,
        turnActive: liveTurnState.turnActive,
        hasLiveStream: liveTurnState.hasLiveStream,
        idleMs: current - lastActivityAt,
      });
    }

    function setBusy(nextBusy) {
      busy = !!nextBusy;
      if (!busy) {
        stopTimer();
        return;
      }
      if (!lastActivityAt) {
        markActivity();
      }
      if (!timer) {
        timer = setInterval(tick, tickMs);
      }
    }

    function updateLiveTurnState(next) {
      liveTurnState = {
        pending: next && typeof next.pending === 'string' ? next.pending : null,
        turnActive: !!(next && next.turnActive),
        hasLiveStream: !!(next && next.hasLiveStream),
      };
    }

    return {
      setBusy: setBusy,
      markActivity: markActivity,
      updateLiveTurnState: updateLiveTurnState,
      dispose: stopTimer,
    };
  }

  global.TARS_LIVE_TURN_WATCHDOG = {
    createLiveTurnWatchdog: createLiveTurnWatchdog,
  };
})(window);
