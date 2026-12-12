package dev.tars.mobile

import android.app.Application
import android.content.Context
import android.os.SystemClock
import android.util.Log
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import okhttp3.sse.EventSource
import java.net.URI

data class MobileUiState(
    val configured: Boolean = false,
    val serverUrl: String = "",
    val apiKey: String = "",
    val workspaces: List<Workspace> = emptyList(),
    val selectedWorkspace: Workspace? = null,
    val sessions: List<SessionSummary> = emptyList(),
    val selectedSessionId: String? = null,
    val history: List<ChatEntry> = emptyList(),
    val draft: String = "",
    val progressLines: List<String> = emptyList(),
    val reasoningText: String = "",
    val streamingText: String = "",
    val turnActive: Boolean = false,
    val loading: Boolean = false,
    val error: String? = null,
)

class TarsViewModel(application: Application) : AndroidViewModel(application) {
    private val preferences = application.getSharedPreferences("tars_mobile", Context.MODE_PRIVATE)
    private var api: TarsApi? = null
    private var watch: EventSource? = null
    private var watchSessionId: String? = null
    private var watchEventOffset = 0
    private var watchCursor = WatchResumeCursor()
    private var watchGeneration = 0
    private var watchReconnectAttempt = 0
    private var watchReconnectJob: Job? = null
    private var watchLivenessJob: Job? = null
    private var sessionSyncJob: Job? = null
    private var sessionRefreshInFlight = false
    private var lastWatchActivityMs = 0L
    private val sessionHistorySyncCache = mutableMapOf<String, SessionHistory>()
    private val sessionHistoryCache = object : LinkedHashMap<String, List<ChatEntry>>(16, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, List<ChatEntry>>?): Boolean =
            size > MAX_CACHED_SESSIONS
    }

    var state = androidx.compose.runtime.mutableStateOf(MobileUiState())
        private set

    init {
        val embeddedServerUrl = BuildConfig.TARS_REMOTE_URL
        val embeddedApiKey = BuildConfig.TARS_API_KEY
        val serverUrl = embeddedServerUrl.ifBlank {
            preferences.getString("server_url", "").orEmpty()
        }
        val apiKey = embeddedApiKey.ifBlank {
            preferences.getString("api_key", "").orEmpty()
        }
        if (serverUrl.isNotBlank() && apiKey.isNotBlank()) {
            connect(serverUrl, apiKey)
        }
    }

    fun connect(serverUrl: String, apiKey: String) {
        val cleanUrl = normalizeServerUrl(serverUrl)
        val cleanKey = apiKey.trim()
        if (cleanUrl == null) {
            state.value = state.value.copy(error = "TARS backend URL must be a valid HTTPS URL")
            return
        }
        if (cleanKey.isBlank()) {
            state.value = state.value.copy(error = "Server URL and API key are required")
            return
        }
        preferences.edit().putString("server_url", cleanUrl).putString("api_key", cleanKey).apply()
        api = TarsApi(ServerConfig(cleanUrl, cleanKey))
        sessionHistoryCache.clear()
        sessionHistorySyncCache.clear()
        cancelSessionSync()
        state.value = state.value.copy(
            configured = true,
            serverUrl = cleanUrl,
            apiKey = cleanKey,
            error = null,
        )
        refreshWorkspaces()
    }

    fun refreshWorkspaces() = request("Could not load workspaces") { service ->
        val workspaces = service.listWorkspaces()
        state.value = state.value.copy(workspaces = workspaces)
        val selected = state.value.selectedWorkspace
        val next = workspaces.firstOrNull { it.id == selected?.id && it.status == "ready" }
            ?: workspaces.firstOrNull { it.status == "ready" }
        if (next != null) selectWorkspace(next) else state.value = state.value.copy(loading = false)
    }

    fun selectWorkspace(workspace: Workspace) = request("Could not load workspace") { service ->
        val sessions = service.listSessions(workspace.id)
        val previousSessionId = state.value.selectedSessionId
        val keepSession = sessions.firstOrNull { it.id == previousSessionId }?.id
            ?: sessions.firstOrNull()?.id
        state.value = state.value.copy(
            selectedWorkspace = workspace,
            sessions = sessions,
        )
        if (keepSession != null) {
            selectSession(keepSession)
        } else {
            rememberCurrentSessionHistory()
            cancelWatch()
            cancelSessionSync()
            state.value = state.value.copy(
                selectedSessionId = null,
                history = emptyList(),
                streamingText = "",
                progressLines = emptyList(),
                reasoningText = "",
                turnActive = false,
            )
        }
    }

    fun selectSession(sessionId: String) {
        if (sessionId.isBlank()) return
        if (
            sessionId == state.value.selectedSessionId &&
            (state.value.history.isNotEmpty() || sessionHistoryCache.containsKey(sessionId))
        ) {
            return
        }
        rememberCurrentSessionHistory()
        cancelSessionSync()
        if (sessionId != state.value.selectedSessionId) {
            cancelWatch()
        }
        val cached = sessionHistoryCache[sessionId]
        if (cached != null) {
            state.value = state.value.copy(
                selectedSessionId = sessionId,
                history = cached,
                streamingText = "",
                progressLines = emptyList(),
                reasoningText = "",
                turnActive = false,
                loading = false,
                error = null,
            )
            startSessionSync(sessionId)
            softRefreshSession(sessionId)
            return
        }
        request("Could not load session") { service ->
            val session = service.sessionHistory(sessionId)
            val history = session.entries
            cacheSessionHistory(sessionId, history, session)
            if (state.value.selectedSessionId != null && state.value.selectedSessionId != sessionId) {
                rememberCurrentSessionHistory()
            }
            state.value = state.value.copy(
                selectedSessionId = sessionId,
                history = history,
                streamingText = "",
                progressLines = emptyList(),
                reasoningText = "",
                turnActive = session.turnActive,
            )
            startSessionSync(sessionId)
            if (session.turnActive) {
                startWatch(sessionId, eventOffset = 0)
            }
        }
    }

    fun createSession() {
        val workspace = state.value.selectedWorkspace ?: return
        request("Could not create session") { service ->
            rememberCurrentSessionHistory()
            cancelWatch()
            cancelSessionSync()
            val sessionId = service.createSession(workspace.id)
            val sessions = service.listSessions(workspace.id)
            cacheSessionHistory(sessionId, emptyList())
            state.value = state.value.copy(
                sessions = sessions,
                selectedSessionId = sessionId,
                history = emptyList(),
                streamingText = "",
                progressLines = emptyList(),
                reasoningText = "",
                turnActive = false,
            )
            startSessionSync(sessionId)
        }
    }

    fun updateDraft(value: String) {
        state.value = state.value.copy(draft = value)
    }

    fun sendMessage(message: String = state.value.draft.trim()) {
        val workspaceId = state.value.selectedWorkspace?.id.orEmpty()
        if (message.isBlank()) return
        request("Could not send message") { service ->
            val sessionId = state.value.selectedSessionId ?: when {
                workspaceId.isNotBlank() -> service.createSession(workspaceId)
                else -> ""
            }
            val historyWithUser = state.value.history + ChatEntry("user", message)
            state.value = state.value.copy(
                draft = "",
                progressLines = listOf("Starting TARS turn…"),
                reasoningText = "",
                streamingText = "",
                turnActive = true,
                selectedSessionId = sessionId,
                history = historyWithUser,
            )
            cacheSessionHistory(sessionId, historyWithUser)
            val start = service.submitChat(workspaceId, sessionId, message)
            val immediateResponse = start.immediateResponse.takeIf(String::isNotBlank)
            immediateResponse?.let { response ->
                val history = state.value.history + ChatEntry("assistant", response)
                cacheSessionHistory(start.sessionId, history)
                state.value = state.value.copy(
                    selectedSessionId = start.sessionId,
                    history = history,
                    progressLines = emptyList(),
                    reasoningText = "",
                    turnActive = false,
                )
                refreshWorkspaces()
            } ?: run {
                startWatch(start.sessionId, start.eventOffset)
            }
        }
    }

    fun clearError() {
        state.value = state.value.copy(error = null)
    }

    override fun onCleared() {
        cancelSessionSync()
        cancelWatch()
        super.onCleared()
    }

    private fun startSessionSync(sessionId: String) {
        sessionSyncJob?.cancel()
        sessionSyncJob = viewModelScope.launch {
            while (state.value.selectedSessionId == sessionId) {
                delay(SESSION_SYNC_INTERVAL_MS)
                softRefreshSession(sessionId)
            }
        }
    }

    private fun cancelSessionSync() {
        sessionSyncJob?.cancel()
        sessionSyncJob = null
    }

    private fun softRefreshSession(sessionId: String) {
        val service = api ?: return
        if (sessionRefreshInFlight) return
        sessionRefreshInFlight = true
        viewModelScope.launch {
            try {
                val session = service.sessionHistory(
                    sessionId,
                    knownHistory = sessionHistorySyncCache[sessionId],
                    allowExport = false,
                )
                val history = session.entries
                cacheSessionHistory(sessionId, history, session)
                if (state.value.selectedSessionId != sessionId) {
                    return@launch
                }
                if (session.turnActive && watchSessionId != sessionId) {
                    startWatch(sessionId, eventOffset = 0)
                }
                if (state.value.turnActive) {
                    return@launch
                }
                if (history != state.value.history) {
                    state.value = state.value.copy(history = history, turnActive = session.turnActive)
                }
            } catch (error: Exception) {
                Log.w(TAG, "Soft session refresh failed for $sessionId", error)
            } finally {
                sessionRefreshInFlight = false
            }
        }
    }

    private fun rememberCurrentSessionHistory() {
        val sessionId = state.value.selectedSessionId ?: return
        if (state.value.turnActive) return
        cacheSessionHistory(sessionId, state.value.history)
    }

    private fun cacheSessionHistory(
        sessionId: String,
        history: List<ChatEntry>,
        sync: SessionHistory? = null,
    ) {
        if (sessionId.isBlank()) return
        sessionHistoryCache[sessionId] = history
        if (sync != null && sync.historyFingerprint.isNotBlank()) {
            sessionHistorySyncCache[sessionId] = sync
        }
        sessionHistorySyncCache.keys.retainAll(sessionHistoryCache.keys)
    }

    private fun startWatch(sessionId: String, eventOffset: Int) {
        val service = api ?: return
        watchReconnectJob?.cancel()
        watchLivenessJob?.cancel()
        watch?.cancel()
        val generation = ++watchGeneration
        watchSessionId = sessionId
        watchEventOffset = eventOffset
        lastWatchActivityMs = SystemClock.elapsedRealtime()
        watch = service.watchSession(
            sessionId = sessionId,
            eventOffset = eventOffset,
            cursor = watchCursor,
            onEvent = { event -> applyWatchEvent(generation, event) },
            onFailure = { error ->
                viewModelScope.launch(Dispatchers.Main) {
                    if (generation != watchGeneration || watchSessionId != sessionId) return@launch
                    scheduleWatchReconnect(sessionId, error)
                }
            },
        )
        watchLivenessJob = viewModelScope.launch(Dispatchers.Main) {
            while (generation == watchGeneration && watchSessionId == sessionId) {
                delay(WATCH_LIVENESS_CHECK_MS)
                if (SystemClock.elapsedRealtime() - lastWatchActivityMs < WATCH_LIVENESS_TIMEOUT_MS) {
                    continue
                }
                scheduleWatchReconnect(sessionId, "Watch stream stopped receiving events")
                return@launch
            }
        }
    }

    private fun scheduleWatchReconnect(sessionId: String, error: String) {
        if (watchSessionId != sessionId || state.value.selectedSessionId != sessionId || !state.value.turnActive) {
            return
        }
        watchGeneration += 1
        watch?.cancel()
        watch = null
        watchLivenessJob?.cancel()
        watchLivenessJob = null
        watchReconnectJob?.cancel()
        watchReconnectAttempt = (watchReconnectAttempt + 1).coerceAtMost(MAX_WATCH_RECONNECT_ATTEMPTS)
        val delayMs = (WATCH_RECONNECT_BASE_DELAY_MS * (1L shl (watchReconnectAttempt - 1)))
            .coerceAtMost(WATCH_RECONNECT_MAX_DELAY_MS)
        state.value = state.value.copy(
            progressLines = appendProgressLine(
                state.value.progressLines,
                "$error. Reconnecting to recover the active turn…",
            ),
            error = null,
            turnActive = true,
        )
        watchReconnectJob = viewModelScope.launch(Dispatchers.Main) {
            delay(delayMs)
            if (watchSessionId == sessionId && state.value.selectedSessionId == sessionId && state.value.turnActive) {
                startWatch(sessionId, watchEventOffset)
            }
        }
    }

    private fun cancelWatch() {
        watchGeneration += 1
        watchReconnectJob?.cancel()
        watchReconnectJob = null
        watchLivenessJob?.cancel()
        watchLivenessJob = null
        watch?.cancel()
        watch = null
        watchSessionId = null
        watchEventOffset = 0
        watchCursor = WatchResumeCursor()
        watchReconnectAttempt = 0
        lastWatchActivityMs = 0L
    }

    private fun applyWatchEvent(generation: Int, event: WatchEvent) {
        viewModelScope.launch(Dispatchers.Main) {
            if (generation != watchGeneration) return@launch
            lastWatchActivityMs = SystemClock.elapsedRealtime()
            event.eventId?.let { watchEventOffset = maxOf(watchEventOffset, it) }
            val activeWatch = watchSessionId
            if (activeWatch != null && state.value.selectedSessionId != activeWatch) {
                return@launch
            }
            when (event.type) {
                "progress" -> {
                    watchCursor = watchCursor.copy(progressOffset = watchCursor.progressOffset + 1)
                    val line = event.payload.optString("text").trim()
                    if (line.isBlank()) return@launch
                    state.value = state.value.copy(
                        progressLines = appendProgressLine(state.value.progressLines, line),
                        turnActive = true,
                    )
                }
                "reasoning_delta" -> {
                    val delta = event.payload.optString("delta")
                    if (delta.isEmpty()) return@launch
                    watchCursor = watchCursor.copy(
                        reasoningCharOffset = watchCursor.reasoningCharOffset + delta.length,
                    )
                    val replace = event.payload.optBoolean("replace", false)
                    val next = if (replace) delta else state.value.reasoningText + delta
                    state.value = state.value.copy(
                        reasoningText = next.takeLast(12_000),
                        turnActive = true,
                    )
                }
                "text_delta" -> {
                    val delta = event.payload.optString("delta")
                    watchCursor = watchCursor.copy(
                        textCharOffset = watchCursor.textCharOffset + delta.length,
                    )
                    state.value = state.value.copy(
                        streamingText = state.value.streamingText + delta,
                        turnActive = true,
                    )
                }
                "fileChanged" -> {
                    watchCursor = watchCursor.copy(
                        fileChangeOffset = watchCursor.fileChangeOffset + 1,
                    )
                }
                "turn_evidence" -> {
                    val rounds = event.payload.optInt("rounds")
                    if (rounds <= 0) return@launch
                    val line = if (rounds == 1) {
                        "1 iteration complete…"
                    } else {
                        "$rounds iterations complete…"
                    }
                    state.value = state.value.copy(
                        progressLines = appendProgressLine(state.value.progressLines, line),
                        turnActive = true,
                    )
                }
                "done" -> {
                    val finishedText = event.payload.optString("text", state.value.streamingText)
                    val history = if (finishedText.isBlank()) state.value.history else {
                        state.value.history + ChatEntry("assistant", finishedText)
                    }
                    val sessionId = state.value.selectedSessionId
                    if (sessionId != null) {
                        cacheSessionHistory(sessionId, history)
                    }
                    state.value = state.value.copy(
                        history = history,
                        streamingText = "",
                        progressLines = emptyList(),
                        reasoningText = "",
                        turnActive = false,
                    )
                    cancelWatch()
                }
                "error" -> {
                    val message = event.payload.optString("message")
                        .ifBlank { event.payload.optString("text") }
                        .ifBlank { "Hosted turn failed" }
                    state.value = state.value.copy(
                        error = message,
                        turnActive = false,
                    )
                }
            }
        }
    }

    private fun appendProgressLine(existing: List<String>, line: String): List<String> {
        val lines = existing.toMutableList()
        if (line.startsWith("Thinking") && lines.lastOrNull()?.startsWith("Thinking") == true) {
            lines[lines.lastIndex] = line
        } else {
            lines.add(line)
        }
        while (lines.size > 40) {
            lines.removeAt(0)
        }
        return lines
    }

    private fun normalizeServerUrl(value: String): String? {
        val url = value.trim().trimEnd('/')
        val uri = runCatching { URI(url) }.getOrNull() ?: return null
        return url.takeIf { uri.scheme.equals("https", ignoreCase = true) && !uri.host.isNullOrBlank() }
    }

    private fun request(failurePrefix: String, block: suspend (TarsApi) -> Unit) {
        val service = api ?: return
        viewModelScope.launch {
            state.value = state.value.copy(loading = true, error = null)
            try {
                block(service)
            } catch (error: Exception) {
                state.value = state.value.copy(
                    error = "$failurePrefix: ${error.message}",
                    turnActive = false,
                )
            } finally {
                state.value = state.value.copy(loading = false)
            }
        }
    }

    companion object {
        private const val TAG = "TarsMobile"
        private const val MAX_CACHED_SESSIONS = 24
        private const val SESSION_SYNC_INTERVAL_MS = 3_000L
        private const val WATCH_LIVENESS_CHECK_MS = 5_000L
        private const val WATCH_LIVENESS_TIMEOUT_MS = 30_000L
        private const val WATCH_RECONNECT_BASE_DELAY_MS = 1_000L
        private const val WATCH_RECONNECT_MAX_DELAY_MS = 15_000L
        private const val MAX_WATCH_RECONNECT_ATTEMPTS = 5
    }
}
