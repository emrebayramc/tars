package dev.tars.mobile

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CenterAlignedTopAppBar
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.material3.rememberDrawerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.material3.Typography
import androidx.lifecycle.viewmodel.compose.viewModel
import kotlinx.coroutines.launch

private val CompactTypography = Typography(
    displayLarge = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.Normal, fontSize = 36.sp, lineHeight = 40.sp),
    displayMedium = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.Normal, fontSize = 28.sp, lineHeight = 32.sp),
    displaySmall = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.Normal, fontSize = 22.sp, lineHeight = 26.sp),
    headlineLarge = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.SemiBold, fontSize = 22.sp, lineHeight = 26.sp),
    headlineMedium = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.SemiBold, fontSize = 18.sp, lineHeight = 22.sp),
    headlineSmall = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.SemiBold, fontSize = 16.sp, lineHeight = 20.sp),
    titleLarge = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.SemiBold, fontSize = 15.sp, lineHeight = 18.sp),
    titleMedium = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.SemiBold, fontSize = 13.sp, lineHeight = 16.sp),
    titleSmall = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.Medium, fontSize = 12.sp, lineHeight = 15.sp),
    bodyLarge = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.Normal, fontSize = 13.sp, lineHeight = 17.sp),
    bodyMedium = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.Normal, fontSize = 12.sp, lineHeight = 16.sp),
    bodySmall = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.Normal, fontSize = 11.sp, lineHeight = 14.sp),
    labelLarge = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.Medium, fontSize = 12.sp, lineHeight = 15.sp),
    labelMedium = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.Medium, fontSize = 11.sp, lineHeight = 14.sp),
    labelSmall = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.Medium, fontSize = 10.sp, lineHeight = 12.sp),
)

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            MaterialTheme(typography = CompactTypography) {
                val model: TarsViewModel = viewModel()
                val state = model.state.value
                if (state.configured) {
                    TarsMobileScreen(state = state, model = model)
                } else {
                    ConnectScreen(model = model, initialUrl = state.serverUrl, initialKey = state.apiKey)
                }
            }
        }
    }
}

@Composable
private fun ConnectScreen(model: TarsViewModel, initialUrl: String, initialKey: String) {
    var serverUrl by remember(initialUrl) { mutableStateOf(initialUrl) }
    var apiKey by remember(initialKey) { mutableStateOf(initialKey) }
    Column(
        modifier = Modifier.fillMaxSize().imePadding().padding(24.dp),
        verticalArrangement = Arrangement.Center,
    ) {
        Text("TARS Mobile", style = MaterialTheme.typography.headlineMedium)
        Spacer(Modifier.height(8.dp))
        Text("Browse your TARS backend workspaces and chat with TARS. Tools run on the backend, never on the phone.")
        Spacer(Modifier.height(20.dp))
        OutlinedTextField(
            value = serverUrl,
            onValueChange = { serverUrl = it },
            label = { Text("TARS backend URL") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        Spacer(Modifier.height(12.dp))
        OutlinedTextField(
            value = apiKey,
            onValueChange = { apiKey = it },
            label = { Text("API key") },
            singleLine = true,
            visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
            modifier = Modifier.fillMaxWidth(),
        )
        Spacer(Modifier.height(16.dp))
        Button(onClick = { model.connect(serverUrl, apiKey) }, modifier = Modifier.fillMaxWidth()) {
            Text("Connect")
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun TarsMobileScreen(state: MobileUiState, model: TarsViewModel) {
    var workspacesExpanded by remember { mutableStateOf(false) }
    val drawerState = rememberDrawerState(initialValue = DrawerValue.Closed)
    val scope = rememberCoroutineScope()
    ModalNavigationDrawer(
        drawerState = drawerState,
        drawerContent = {
            ModalDrawerSheet {
                WorkspaceDrawer(
                    state = state,
                    model = model,
                    onSessionChosen = { scope.launch { drawerState.close() } },
                )
            }
        },
    ) {
        Scaffold(
            topBar = {
                CenterAlignedTopAppBar(
                    navigationIcon = {
                        TextButton(onClick = { scope.launch { drawerState.open() } }) {
                            Text("Sessions")
                        }
                    },
                    title = {
                        Box {
                            TextButton(onClick = { workspacesExpanded = true }) {
                                Text(state.selectedWorkspace?.name ?: "Choose workspace")
                            }
                            DropdownMenu(
                                expanded = workspacesExpanded,
                                onDismissRequest = { workspacesExpanded = false },
                            ) {
                                state.workspaces.forEach { workspace ->
                                    DropdownMenuItem(
                                        text = { Text(workspace.name) },
                                        onClick = {
                                            workspacesExpanded = false
                                            model.selectWorkspace(workspace)
                                        },
                                    )
                                }
                            }
                        }
                    },
                    actions = {
                        TextButton(onClick = model::refreshWorkspaces) { Text("Refresh") }
                    },
                    colors = TopAppBarDefaults.centerAlignedTopAppBarColors(),
                )
            },
        ) { padding ->
            ChatScreen(state = state, model = model, padding = padding)
        }
    }
}

@Composable
private fun WorkspaceDrawer(
    state: MobileUiState,
    model: TarsViewModel,
    onSessionChosen: () -> Unit = {},
) {
    Column(
        modifier = Modifier.fillMaxSize().padding(horizontal = 16.dp).verticalScroll(rememberScrollState()),
    ) {
        Spacer(Modifier.height(24.dp))
        Text("Workspaces", style = MaterialTheme.typography.titleMedium)
        state.workspaces.forEach { workspace ->
            Text(
                text = workspace.name,
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = if (workspace.id == state.selectedWorkspace?.id) FontWeight.Bold else FontWeight.Normal,
                modifier = Modifier.fillMaxWidth().clickable { model.selectWorkspace(workspace) }.padding(horizontal = 8.dp, vertical = 6.dp),
            )
        }
        Spacer(Modifier.height(12.dp))
        HorizontalDivider()
        Spacer(Modifier.height(12.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("Sessions", style = MaterialTheme.typography.titleMedium, modifier = Modifier.weight(1f))
            TextButton(onClick = model::createSession) { Text("New") }
        }
        if (state.sessions.isEmpty()) {
            Text(
                text = "No sessions for this workspace yet. Tap New, or open one from the IDE first.",
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.padding(8.dp),
            )
        }
        state.sessions.forEach { session ->
            Text(
                text = session.title,
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = if (session.id == state.selectedSessionId) FontWeight.Bold else FontWeight.Normal,
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable {
                        model.selectSession(session.id)
                        onSessionChosen()
                    }
                    .padding(horizontal = 8.dp, vertical = 6.dp),
            )
        }
    }
}

@Composable
private fun ChatScreen(state: MobileUiState, model: TarsViewModel, padding: PaddingValues) {
    val listState = rememberLazyListState()
    val nextAction = nextActionFromHistory(state.history)
    val streamItemCount =
        state.history.size +
            (if (nextAction != null && !state.turnActive) 1 else 0) +
            (if (state.reasoningText.isNotBlank()) 1 else 0) +
            (if (state.progressLines.isNotEmpty()) 1 else 0) +
            (if (state.streamingText.isNotBlank()) 1 else 0)
    LaunchedEffect(streamItemCount, state.reasoningText.length, state.streamingText.length) {
        if (streamItemCount > 0) {
            listState.animateScrollToItem(streamItemCount - 1)
        }
    }
    Column(modifier = Modifier.fillMaxSize().imePadding().padding(padding).padding(horizontal = 8.dp)) {
        state.error?.let { error ->
            Card(modifier = Modifier.fillMaxWidth().padding(top = 6.dp)) {
                Row(modifier = Modifier.padding(8.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        error,
                        color = MaterialTheme.colorScheme.error,
                        style = MaterialTheme.typography.bodySmall,
                        modifier = Modifier.weight(1f),
                    )
                    TextButton(onClick = model::clearError) { Text("Dismiss") }
                }
            }
        }
        if (state.loading || state.turnActive) {
            LinearProgressIndicator(modifier = Modifier.fillMaxWidth().padding(top = 6.dp))
        }
        LazyColumn(
            state = listState,
            modifier = Modifier.weight(1f),
            contentPadding = PaddingValues(vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            items(state.history) { entry -> ChatBubble(entry) }
            if (nextAction != null && !state.turnActive) {
                item {
                    Button(
                        onClick = { model.sendMessage(nextAction) },
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text("Continue: $nextAction")
                    }
                }
            }
            if (state.reasoningText.isNotBlank()) {
                item {
                    Card(modifier = Modifier.fillMaxWidth()) {
                        Column(modifier = Modifier.padding(8.dp)) {
                            Text(
                                "Thinking",
                                style = MaterialTheme.typography.titleSmall,
                                fontWeight = FontWeight.Bold,
                            )
                            Spacer(Modifier.height(2.dp))
                            Text(
                                state.reasoningText,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }
            }
            if (state.progressLines.isNotEmpty()) {
                item {
                    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        state.progressLines.takeLast(16).forEach { line ->
                            Text(
                                line,
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.primary,
                            )
                        }
                    }
                }
            }
            if (state.streamingText.isNotBlank()) {
                item { ChatBubble(ChatEntry("assistant", state.streamingText)) }
            }
            if (
                state.history.isEmpty() &&
                state.streamingText.isEmpty() &&
                state.progressLines.isEmpty() &&
                state.reasoningText.isEmpty()
            ) {
                item {
                    Text(
                        "Choose a workspace, or ask TARS to clone one: clone https://github.com/owner/repository.git",
                        style = MaterialTheme.typography.bodySmall,
                    )
                }
            }
        }
        Row(verticalAlignment = Alignment.Bottom, modifier = Modifier.padding(bottom = 8.dp)) {
            OutlinedTextField(
                value = state.draft,
                onValueChange = model::updateDraft,
                label = { Text("Ask TARS", style = MaterialTheme.typography.labelMedium) },
                textStyle = MaterialTheme.typography.bodyMedium,
                modifier = Modifier.weight(1f),
                enabled = !state.turnActive,
            )
            Spacer(Modifier.width(8.dp))
            Button(
                onClick = model::sendMessage,
                enabled = state.draft.isNotBlank() && !state.turnActive,
            ) { Text("Send", style = MaterialTheme.typography.labelLarge) }
        }
    }
}

private fun nextActionFromHistory(history: List<ChatEntry>): String? {
    val nextActionPattern = Regex("^(Recommended\\s+)?Next action:\\s*(.+)$", RegexOption.IGNORE_CASE)
    val latestAssistantMessage = history.lastOrNull()?.takeIf { it.role == "assistant" } ?: return null
    val actions = latestAssistantMessage.content
        .lineSequence()
        .map { it.trim() }
        .mapNotNull { line -> nextActionPattern.matchEntire(line)?.groupValues?.getOrNull(2)?.trim() }
        .filter(String::isNotBlank)
        .toList()
    return actions.lastOrNull { !it.equals("No action.", ignoreCase = true) }
}

@Composable
private fun ChatBubble(entry: ChatEntry) {
    val user = entry.role == "user"
    val background = if (user) MaterialTheme.colorScheme.primaryContainer else Color.Transparent
    Card(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.background(background).padding(8.dp)) {
            Text(
                if (user) "You" else "TARS",
                style = MaterialTheme.typography.labelMedium,
                fontWeight = FontWeight.Bold,
            )
            Spacer(Modifier.height(2.dp))
            Text(entry.content, style = MaterialTheme.typography.bodyMedium)
        }
    }
}
