package dev.tars.mobile

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.EventListener
import okhttp3.FormBody
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.sse.EventSource
import okhttp3.sse.EventSourceListener
import okhttp3.sse.EventSources
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

private val jsonMediaType = "application/json; charset=utf-8".toMediaType()

data class ServerConfig(val baseUrl: String, val apiKey: String)

data class Workspace(
    val id: String,
    val name: String,
    val status: String,
    val branch: String,
    val head: String,
    val error: String,
)

data class SessionSummary(val id: String, val title: String, val updatedAt: String)

data class ChatEntry(val role: String, val content: String)

data class SessionHistory(
    val entries: List<ChatEntry>,
    val turnActive: Boolean,
    val historyLength: Int = entries.size,
    val historyFingerprint: String = "",
)

data class ChatStart(
    val sessionId: String,
    val eventOffset: Int,
    val immediateResponse: String = "",
)

data class WatchEvent(
    val type: String,
    val payload: JSONObject,
    val eventId: Int? = null,
)

data class WatchResumeCursor(
    val progressOffset: Int = 0,
    val textCharOffset: Int = 0,
    val reasoningCharOffset: Int = 0,
    val fileChangeOffset: Int = 0,
)

class TarsApi(private val config: ServerConfig) {
    private val client = OkHttpClient.Builder()
        .eventListener(EventListener.NONE)
        .connectTimeout(30, TimeUnit.SECONDS)
        .readTimeout(120, TimeUnit.SECONDS)
        .writeTimeout(60, TimeUnit.SECONDS)
        .callTimeout(180, TimeUnit.SECONDS)
        .build()
    private val sseClient = client.newBuilder()
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .callTimeout(0, TimeUnit.MILLISECONDS)
        .build()
    private val baseUrl = config.baseUrl.trim().trimEnd('/')

    suspend fun listWorkspaces(): List<Workspace> = jsonRequest("/api/workspaces").let { body ->
        body.getJSONArray("workspaces").mapObjects(::workspace)
    }

    suspend fun listSessions(workspaceId: String): List<SessionSummary> {
        val body = jsonRequest("/api/workspaces/$workspaceId/sessions")
        return body.getJSONArray("sessions").mapObjects(::sessionSummary)
    }

    suspend fun createSession(workspaceId: String): String {
        val body = jsonRequest("/api/workspaces/$workspaceId/sessions", method = "POST")
        return body.getString("session_id")
    }

    suspend fun sessionHistory(
        sessionId: String,
        knownHistory: SessionHistory? = null,
        allowExport: Boolean = true,
    ): SessionHistory {
        val selectBody = JSONObject().put("id", sessionId)
        knownHistory?.takeIf { it.historyLength > 0 && it.historyFingerprint.isNotBlank() }?.let {
            selectBody.put("known_history_length", it.historyLength)
            selectBody.put("known_history_fingerprint", it.historyFingerprint)
        }
        val selected = runCatching {
            jsonRequest("/api/sessions/select", method = "POST", json = selectBody)
        }.getOrNull()
        if (selected != null && (selected.optBoolean("ok") || selected.has("history") || selected.has("history_delta"))) {
            val mode = selected.optString("history_mode")
            val entries = when {
                mode == "append" && knownHistory != null ->
                    knownHistory.entries + (selected.optJSONArray("history_delta")?.mapObjects(::chatEntry) ?: emptyList())
                else -> selected.optJSONArray("history")?.mapObjects(::chatEntry) ?: emptyList()
            }
            return SessionHistory(
                entries = entries,
                turnActive = selected.optBoolean("turn_active", false),
                historyLength = selected.optInt("history_length", entries.size),
                historyFingerprint = selected.optString("history_fingerprint"),
            )
        }
        if (!allowExport) {
            throw IllegalStateException("Session refresh did not return history")
        }
        val body = jsonRequest("/api/sessions/export/$sessionId")
        return SessionHistory(
            entries = body.optJSONArray("history")?.mapObjects(::chatEntry) ?: emptyList(),
            turnActive = false,
        )
    }

    suspend fun submitChat(workspaceId: String, sessionId: String, message: String): ChatStart =
        withContext(Dispatchers.IO) {
            val form = FormBody.Builder().apply {
                workspaceId.takeIf(String::isNotBlank)?.let { add("workspace_id", it) }
                sessionId.takeIf(String::isNotBlank)?.let { add("session_id", it) }
                add("message", message)
            }.build()
            val request = requestBuilder("/api/chat").post(form).build()
            val body = executeJson(request)
            ChatStart(
                sessionId = body.getString("session_id"),
                eventOffset = body.optInt("event_offset"),
                immediateResponse = body.optString("immediate_response"),
            )
        }

    fun watchSession(
        sessionId: String,
        eventOffset: Int,
        cursor: WatchResumeCursor,
        onEvent: (WatchEvent) -> Unit,
        onFailure: (String) -> Unit,
    ): EventSource {
        val query = buildList {
            add("event_offset=$eventOffset")
            add("progress_offset=${cursor.progressOffset}")
            add("text_char_offset=${cursor.textCharOffset}")
            add("reasoning_char_offset=${cursor.reasoningCharOffset}")
            add("file_change_offset=${cursor.fileChangeOffset}")
        }.joinToString("&")
        val request = requestBuilder(
            "/api/sessions/$sessionId/watch?$query"
        ).header("Accept", "text/event-stream").build()
        return EventSources.createFactory(sseClient).newEventSource(
            request,
            object : EventSourceListener() {
                override fun onEvent(
                    eventSource: EventSource,
                    id: String?,
                    type: String?,
                    data: String,
                ) {
                    val payload = runCatching { JSONObject(data) }.getOrElse { JSONObject() }
                    onEvent(WatchEvent(type ?: "message", payload, id?.toIntOrNull()))
                }

                override fun onClosed(eventSource: EventSource) {
                    onFailure("Watch stream closed")
                }
                override fun onFailure(
                    eventSource: EventSource,
                    throwable: Throwable?,
                    response: Response?,
                ) {
                    val code = response?.code
                    if (code != null && code != 200) {
                        onFailure("Watch stream failed ($code)")
                    } else if (throwable != null) {
                        onFailure(
                            "Watch stream disconnected: ${throwable.message ?: throwable.javaClass.simpleName}"
                        )
                    }
                    response?.close()
                }
            },
        )
    }

    private suspend fun jsonRequest(
        path: String,
        method: String = "GET",
        json: JSONObject? = null,
    ): JSONObject = withContext(Dispatchers.IO) {
        val builder = requestBuilder(path)
        when (method) {
            "POST" -> builder.post((json ?: JSONObject()).toString().toRequestBody(jsonMediaType))
            else -> builder.get()
        }
        executeJson(builder.build())
    }

    private fun requestBuilder(path: String): Request.Builder = Request.Builder()
        .url("$baseUrl$path")
        .header("Authorization", "Bearer ${config.apiKey}")
        .header("Accept", "application/json")

    private fun executeJson(request: Request): JSONObject = client.newCall(request).execute().use { response ->
        val text = response.body?.string().orEmpty()
        if (!response.isSuccessful) {
            val message = runCatching {
                JSONObject(text).let { it.optString("error").ifBlank { it.optString("detail") } }
            }.getOrNull()
            throw IllegalStateException(
                message?.takeIf(String::isNotBlank) ?: "Request failed (${response.code})"
            )
        }
        JSONObject(text)
    }

    private fun workspace(value: JSONObject) = Workspace(
        id = value.getString("id"),
        name = value.optString("name", "Workspace"),
        status = value.optString("status"),
        branch = value.optString("branch"),
        head = value.optString("head"),
        error = value.optString("error"),
    )

    private fun sessionSummary(value: JSONObject) = SessionSummary(
        id = value.getString("id"),
        title = value.optString("title", "Untitled"),
        updatedAt = value.optString("updated_at"),
    )

    private fun chatEntry(value: JSONObject) = ChatEntry(
        role = value.optString("role", "assistant"),
        content = value.optString("content"),
    )
}

private fun <T> JSONArray.mapObjects(mapper: (JSONObject) -> T): List<T> = buildList {
    for (index in 0 until length()) {
        optJSONObject(index)?.let { add(mapper(it)) }
    }
}
