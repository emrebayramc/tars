(function() {
  var audioCtx = null;
  var unlocked = false;
  var unlocking = false;
  var unlockEvents = ['pointerdown', 'keydown', 'click'];

  function getUnlockedAudioContext() {
    if (!unlocked || !audioCtx || audioCtx.state !== 'running') return null;
    return audioCtx;
  }

  function hasActiveUserGesture(event) {
    if (event && event.isTrusted === false) return false;
    if (navigator.userActivation && !navigator.userActivation.isActive) return false;
    return true;
  }

  function removeUnlockListeners() {
    unlockEvents.forEach(function(eventName) {
      window.removeEventListener(eventName, unlockAudio, { capture: true });
    });
  }

  function markUnlockedIfRunning() {
    if (audioCtx && audioCtx.state === 'running') {
      unlocked = true;
      removeUnlockListeners();
      return true;
    }
    return false;
  }

  function unlockAudio(event) {
    if (unlocking || (unlocked && audioCtx && audioCtx.state === 'running')) return;
    if (!hasActiveUserGesture(event)) return;

    if (!audioCtx) {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      try {
        audioCtx = new Ctx();
      } catch (e) {
        return;
      }
    }

    if (markUnlockedIfRunning()) return;

    unlocking = true;
    unlocked = false;
    try {
      audioCtx.resume().then(function() {
        markUnlockedIfRunning();
      }, function() {
        unlocked = false;
      }).then(function() {
        unlocking = false;
      });
    } catch (e) {
      unlocked = false;
      unlocking = false;
    }
  }

  unlockEvents.forEach(function(eventName) {
    window.addEventListener(eventName, unlockAudio, { capture: true });
  });

  var TARS_TONE_VOLUME_MULTIPLIER = 4;
  var MAX_TARS_TONE_VOLUME = 0.2;

  function playTone(ctx, frequency, start, duration, type, volume) {
    var osc = ctx.createOscillator();
    var gain = ctx.createGain();
    var baseVolume = volume === undefined ? 0.045 : volume;
    var targetVolume = Math.min(
      baseVolume * TARS_TONE_VOLUME_MULTIPLIER,
      MAX_TARS_TONE_VOLUME
    );
    osc.type = type || 'sine';
    osc.frequency.setValueAtTime(frequency, start);
    gain.gain.setValueAtTime(0.0001, start);
    gain.gain.exponentialRampToValueAtTime(targetVolume, start + 0.015);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + duration);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(start);
    osc.stop(start + duration + 0.02);
  }

  function playPattern(kind) {
    var ctx = getUnlockedAudioContext();
    if (!ctx) return;
    var now = ctx.currentTime + 0.015;
    if (kind === 'waiting') {
      playTone(ctx, 587.33, now, 0.11, 'triangle', 0.04);
      playTone(ctx, 880.00, now + 0.14, 0.18, 'triangle', 0.04);
    } else if (kind === 'error') {
      playTone(ctx, 220.00, now, 0.16, 'sawtooth', 0.035);
      playTone(ctx, 174.61, now + 0.13, 0.20, 'sawtooth', 0.035);
    } else {
      playTone(ctx, 659.25, now, 0.09, 'sine', 0.035);
      playTone(ctx, 783.99, now + 0.10, 0.09, 'sine', 0.035);
      playTone(ctx, 1046.50, now + 0.20, 0.16, 'sine', 0.035);
    }
  }

  function resultLooksLikeWaiting(text) {
    var s = String(text || '').trim().toLowerCase();
    if (!s) return false;
    return /\?\s*$/.test(s) || /\b(do you want|should i|which option|please choose|choose one|waiting for|need your input)\b/.test(s);
  }

  window.tarsPlayTurnSound = function(kind) {
    playPattern(kind === 'waiting' || kind === 'error' ? kind : 'completed');
  };
  window.tarsPlayTurnResult = function(text, fallbackKind) {
    playPattern(resultLooksLikeWaiting(text) ? 'waiting' : (fallbackKind || 'completed'));
  };
})();
