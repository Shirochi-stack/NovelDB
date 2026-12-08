package com.shirochi.npia.app.ui

import android.text.format.Formatter
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.text.input.KeyboardType
import com.shirochi.npia.core.ChapterRangeText
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.shirochi.npia.app.AppViewModel
import com.shirochi.npia.app.FileActions
import com.shirochi.npia.app.Route
import com.shirochi.npia.app.model.JobItem
import com.shirochi.npia.app.model.JobState
import com.shirochi.npia.app.model.QueueSelection
import com.shirochi.npia.app.model.QueueView
import com.shirochi.npia.app.model.UploadState
import com.shirochi.npia.app.model.RunSummary
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File

@Composable
fun QueueScreen(model: AppViewModel, topBar: TopBarState) {
    val manager = model.manager
    val jobs by manager.jobs.collectAsStateWithLifecycle()
    val uploads by manager.uploadStates.collectAsStateWithLifecycle()
    val shareRuns by manager.shareRuns.collectAsStateWithLifecycle()
    val hasFinished = jobs.any { !it.state.isActive }
    val activeCount = jobs.count { it.state.isActive }
    val view = model.queueView
    var confirmStopAll by remember { mutableStateOf(false) }
    var selection by remember { mutableStateOf(QueueSelection()) }
    // Finished jobs with files left are the ones that can be shared and uploaded.
    val selectable = QueueSelection.selectable(jobs, manager.outputDirectory)
    val selectableIds = selectable.map { it.id }.toSet()
    LaunchedEffect(selectableIds) { selection = selection.pruned(selectableIds) }
    BackHandler(enabled = selection.active || view == QueueView.LOG) {
        if (selection.active) selection = selection.clear() else model.queueView = QueueView.JOBS
    }
    LaunchedEffect(hasFinished, activeCount, view) {
        val actions: @Composable () -> Unit = {
            if (activeCount > 0) {
                TextButton(onClick = { if (activeCount > 1) confirmStopAll = true else manager.cancelAll() }) { Text("Stop all") }
            }
            if (hasFinished) TextButton(onClick = { manager.clearFinished() }) { Text("Clear finished") }
        }
        topBar.actions = if (view == QueueView.JOBS && (hasFinished || activeCount > 0)) actions else null
    }
    if (confirmStopAll) {
        AlertDialog(
            onDismissRequest = { confirmStopAll = false },
            title = { Text("Stop all $activeCount downloads?") },
            text = { Text("Running and queued downloads are cancelled. Chapters already downloaded are kept in the cache.") },
            confirmButton = {
                TextButton(onClick = {
                    confirmStopAll = false
                    manager.cancelAll()
                }) { Text("Stop all") }
            },
            dismissButton = { TextButton(onClick = { confirmStopAll = false }) { Text("Keep going") } },
        )
    }

    Column(Modifier.fillMaxSize()) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            FilterChip(selected = view == QueueView.JOBS, onClick = { model.queueView = QueueView.JOBS }, label = { Text("Jobs") })
            FilterChip(selected = view == QueueView.LOG, onClick = { model.queueView = QueueView.LOG }, label = { Text("Log") })
            Spacer(Modifier.weight(1f))
            if (view == QueueView.JOBS && !selection.active && selectable.isNotEmpty()) {
                TextButton(onClick = { selection = selection.begin() }) { Text("Select") }
            }
        }
        HorizontalDivider()
        when (view) {
            QueueView.JOBS -> QueueJobs(model, jobs, uploads, shareRuns, selection, { selection = it }, selectableIds, Modifier.weight(1f))
            QueueView.LOG -> QueueLogView(model, jobs, Modifier.weight(1f))
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun QueueJobs(
    model: AppViewModel,
    jobs: List<JobItem>,
    uploads: Map<String, UploadState>,
    shareRuns: List<RunSummary>,
    selection: QueueSelection,
    onSelection: (QueueSelection) -> Unit,
    selectableIds: Set<String>,
    modifier: Modifier = Modifier,
) {
    val manager = model.manager
    val context = LocalContext.current
    var reading by remember { mutableStateOf<File?>(null) }
    // The jobs "Upload chapters" was tapped for, while its dialog asks for the range.
    var uploadChapters by remember { mutableStateOf<List<String>?>(null) }
    // The selected jobs' links and files, while "Share" asks which of the two to hand over.
    var shareChoice by remember { mutableStateOf<Pair<String, List<File>>?>(null) }
    if (jobs.isEmpty()) {
        Box(modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text("No downloads yet. Add a URL to start.", color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        return
    }
    val batchFiles = shareRuns.map { it.id to it.shareEpubs(jobs, manager.outputDirectory) }
        .filter { (_, files) -> files.size > 1 }
    val jobPaths = jobs.flatMap { it.files(manager.outputDirectory) }.map { it.absolutePath }.toSet()
    val sharedUploads = uploads.values.filter { it.paths.distinct().size > 1 && it.paths.any { path -> path in jobPaths } }
    val batchForUpload = sharedUploads.associate { state ->
        state.path to batchFiles.firstOrNull { (_, files) ->
            val paths = files.map { it.absolutePath }.toSet()
            state.paths.all { it in paths }
        }?.first
    }
    Column(modifier) {
        if (selection.active) {
            Row(Modifier.fillMaxWidth().padding(start = 16.dp, end = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(
                    if (selection.count == 0) "Select finished downloads" else "${selection.count} selected",
                    Modifier.weight(1f),
                    style = MaterialTheme.typography.titleSmall,
                )
                TextButton(
                    onClick = { onSelection(selection.selectAll(selectableIds)) },
                    enabled = selectableIds.isNotEmpty() && selection.count < selectableIds.size,
                ) { Text("Select all finished") }
                TextButton(onClick = { onSelection(selection.clear()) }) { Text("Cancel") }
            }
            HorizontalDivider()
        }
        LazyColumn(Modifier.weight(1f).fillMaxWidth()) {
            if (!selection.active) {
                items(batchFiles, key = { "share-run|" + it.first }) { (id, files) ->
                    SharedQueueRow(model, files, sharedUploads.filter { batchForUpload[it.path] == id })
                    HorizontalDivider()
                }
                items(sharedUploads.filter { batchForUpload[it.path] == null }, key = { "shared-upload|" + it.path }) { state ->
                    val files = state.paths.distinct().map(::File).filter { it.isFile }
                    SharedQueueRow(model, files, listOf(state))
                    HorizontalDivider()
                }
            }
            items(jobs, key = { it.id }) { job ->
                val canSelect = job.id in selectableIds
                val files = job.files(manager.outputDirectory).filter { it.exists() }
                val paths = files.map { it.absolutePath }.toSet()
                // Shared archives have their own row instead of repeating under every book.
                val jobUploads = uploads.values.filter { state -> state.paths.distinct().size == 1 && state.paths.any { it in paths } }.distinctBy { it.path }
                Column(
                    Modifier.fillMaxWidth().combinedClickable(
                        onClick = {
                            if (!selection.active) model.push(Route.JobDetail(job.id)) else if (canSelect) onSelection(selection.toggle(job.id))
                        },
                        onLongClick = { if (canSelect) onSelection(if (selection.active) selection.toggle(job.id) else selection.begin(job.id)) },
                    ),
                ) {
                    Row(verticalAlignment = Alignment.Top) {
                        if (selection.active) {
                            Checkbox(
                                checked = selection.isSelected(job.id),
                                onCheckedChange = { if (canSelect) onSelection(selection.toggle(job.id)) },
                                enabled = canSelect,
                                modifier = Modifier.padding(start = 4.dp),
                            )
                        }
                        Column(Modifier.weight(1f)) {
                            JobRow(job, Modifier.padding(start = if (selection.active) 4.dp else 16.dp, end = 16.dp, top = 12.dp))
                            if (!selection.active) {
                                Row(Modifier.padding(start = 8.dp).horizontalScroll(rememberScrollState())) {
                                    if (job.state.isActive) {
                                        TextButton(enabled = !job.stopRequested, onClick = { manager.cancel(job.id) }) { Text(if (job.stopRequested) "Stopping…" else "Cancel") }
                                    } else {
                                        if (job.state != JobState.FINISHED) TextButton(onClick = { manager.retry(job.id) }) { Text("Retry") }
                                        if (files.isNotEmpty()) {
                                            TextButton(onClick = {
                                                val book = FileActions.readerFile(files)
                                                if (book != null) reading = book
                                                else if (!FileActions.open(context, files[0])) manager.message("No app can open ${files[0].name}")
                                            }) { Text("Open") }
                                            // An uploaded book shares its link; the file is the other button, named as such.
                                            if (job.uploads.isNotEmpty()) {
                                                TextButton(onClick = { FileActions.shareText(context, job.shareLinks) }) { Text("Share link") }
                                            }
                                            TextButton(onClick = { FileActions.share(context, files) }) {
                                                Text(if (job.uploads.isNotEmpty()) "Share file" else "Share")
                                            }
                                            if (canSelect) {
                                                TextButton(onClick = {
                                                    model.requestUpload { if (!manager.uploadJobs(listOf(job.id))) manager.message("Nothing left to upload.") }
                                                }) { Text("Upload") }
                                            }
                                        }
                                        if (job.libraryTarget == null) {
                                            TextButton(onClick = { uploadChapters = listOf(job.id) }) { Text("Upload chapters") }
                                        }
                                        TextButton(onClick = { manager.remove(job.id, deleteFiles = false) }) { Text("Remove") }
                                    }
                                }
                            }
                            for (state in jobUploads) {
                                Column(Modifier.padding(start = if (selection.active) 4.dp else 16.dp, end = 16.dp, bottom = 4.dp)) {
                                    UploadStatus(model, state, onRetry = { model.requestUpload { manager.retryUpload(state) } })
                                }
                            }
                        }
                    }
                    HorizontalDivider()
                }
            }
        }
        if (selection.active) {
            val selectedFiles = QueueSelection.files(jobs, selection, manager.outputDirectory)
            Surface(tonalElevation = 3.dp, modifier = Modifier.fillMaxWidth()) {
                Row(
                    Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        if (selection.count == 0) "None selected" else "${selection.count} selected · ${selectedFiles.size} files",
                        Modifier.weight(1f),
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    OutlinedButton(
                        enabled = selectedFiles.isNotEmpty(),
                        onClick = {
                            // Uploaded books have links to share: ask which, instead of sending the files.
                            val links = jobs.filter { it.id in selection.ids }.flatMap { job -> job.uploads.map { it.link } }.distinct().joinToString("\n")
                            if (links.isNotEmpty()) shareChoice = links to selectedFiles
                            else if (FileActions.share(context, selectedFiles)) onSelection(selection.clear()) else manager.message("Nothing left to share.")
                        },
                    ) { Text("Share") }
                    Button(
                        enabled = selectedFiles.isNotEmpty(),
                        onClick = {
                            val ids = selection.ids
                            model.requestUpload { if (!manager.uploadJobs(ids)) manager.message("Nothing left to upload.") }
                            onSelection(selection.clear())
                        },
                    ) { Text("Upload") }
                }
            }
            Row(Modifier.fillMaxWidth().padding(horizontal = 8.dp), horizontalArrangement = Arrangement.End) {
                TextButton(enabled = selection.count > 0, onClick = { uploadChapters = selection.ids.toList() }) { Text("Upload chapters") }
            }
        }
    }
    reading?.let { file -> LibraryReader(file, model) { reading = null } }
    uploadChapters?.let { ids ->
        UploadChaptersDialog(ids.size, onDismiss = { uploadChapters = null }) { from, to, list ->
            uploadChapters = null
            model.requestUpload { if (!manager.uploadChapters(ids, from, to, list)) manager.message("Nothing to upload chapters of.") }
            if (selection.active) onSelection(selection.clear())
        }
    }
    shareChoice?.let { (links, files) ->
        AlertDialog(
            onDismissRequest = { shareChoice = null },
            title = { Text("Share what?") },
            text = { Text("These downloads were uploaded. Share their links, or the ${files.size} file${if (files.size == 1) "" else "s"} themselves.") },
            confirmButton = {
                TextButton(onClick = {
                    shareChoice = null
                    if (FileActions.shareText(context, links)) onSelection(selection.clear())
                }) { Text("Share links") }
            },
            dismissButton = {
                TextButton(onClick = {
                    shareChoice = null
                    if (FileActions.share(context, files)) onSelection(selection.clear()) else manager.message("Nothing left to share.")
                }) { Text("Share files") }
            },
        )
    }
}

/** A completed batch, or an archive uploaded from a manual selection. */
@Composable
private fun SharedQueueRow(model: AppViewModel, files: List<File>, uploads: List<UploadState>) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var preparing by remember { mutableStateOf(false) }
    val name = if (files.size > 1) com.shirochi.npia.upload.ZipBundling.baseName(files.map { it.name }) + ".zip"
        else uploads.firstOrNull()?.fileName ?: "Shared archive"
    Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp)) {
        Text(name, style = MaterialTheme.typography.titleSmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
        Text(
            if (preparing) "Preparing ZIP…" else if (files.size > 1) files.size.toString() + " files · Share directly as ZIP" else "Original files unavailable",
            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        TextButton(enabled = files.size > 1 && !preparing, onClick = {
            preparing = true
            scope.launch {
                try {
                    val archive = withContext(Dispatchers.IO) { FileActions.batchZip(context, files) }
                    if (!FileActions.share(context, listOf(archive))) model.manager.message("No app can share the ZIP.")
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    model.manager.message("Could not create ZIP: " + com.shirochi.npia.app.model.compactUploadError(e.message.orEmpty()))
                } finally {
                    preparing = false
                }
            }
        }) { Text("Share") }
        uploads.forEach { state ->
            UploadStatus(model, state, onRetry = { model.requestUpload { model.manager.retryUpload(state) } })
        }
    }
}

/**
 * Asks which chapters to upload (`4`, `4-7` or `4,7`). They are cut out of the saved files
 * (`ChapterCut`) and uploaded; nothing is downloaded again.
 */
@Composable
fun UploadChaptersDialog(books: Int, onDismiss: () -> Unit, onUpload: (Int, Int, String) -> Unit) {
    var text by remember { mutableStateOf("") }
    val typed = ChapterRangeText.read(text)
    val from = typed.from
    val to = typed.to
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Upload chapters") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    "Chapters of ${if (books == 1) "this book" else "each of the $books books"} to upload, such as 4, 4-7 or 4,7. " +
                        "They are taken from the saved files. Nothing is downloaded again.",
                    style = MaterialTheme.typography.bodyMedium,
                )
                OutlinedTextField(
                    value = text,
                    onValueChange = { text = it },
                    singleLine = true,
                    label = { Text("Chapters") },
                    placeholder = { Text("4, 4-7 or 4,7") },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
                    supportingText = { if (from != null && to != null) Text("Uploads chapter${if (to > from) "s" else ""} ${ChapterRangeText.named(from, to, typed.list)}") },
                )
            }
        },
        confirmButton = {
            TextButton(enabled = from != null && to != null, onClick = { if (from != null && to != null) onUpload(from, to, typed.list) }) { Text("Upload") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
fun JobRow(job: JobItem, modifier: Modifier = Modifier) {
    Column(modifier, verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(stateMark(job.state), color = stateColor(job.state))
            Text(job.displayTitle, Modifier.weight(1f).padding(start = 8.dp), maxLines = 1, overflow = TextOverflow.Ellipsis)
            job.source?.let { Text(it.raw, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
        }
        if (job.state == JobState.RUNNING) {
            LinearProgressIndicator(progress = { job.fraction.toFloat() }, modifier = Modifier.fillMaxWidth())
        }
        Text(
            job.status,
            style = MaterialTheme.typography.bodySmall,
            color = if (job.state == JobState.FAILED) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

private fun stateMark(state: JobState) = when (state) {
    JobState.QUEUED -> "\u25cb"
    JobState.RUNNING -> "\u2193"
    JobState.FINISHED -> "\u2713"
    JobState.FAILED -> "!"
    JobState.CANCELLED -> "\u00d7"
}

@Composable
private fun stateColor(state: JobState) = when (state) {
    JobState.RUNNING -> MaterialTheme.colorScheme.primary
    JobState.FINISHED -> MaterialTheme.colorScheme.tertiary
    JobState.FAILED -> MaterialTheme.colorScheme.error
    else -> MaterialTheme.colorScheme.onSurfaceVariant
}

@Composable
fun JobDetailScreen(model: AppViewModel, id: String) {
    val manager = model.manager
    val jobs by manager.jobs.collectAsStateWithLifecycle()
    val job = jobs.firstOrNull { it.id == id }
    val context = LocalContext.current
    var confirmRemove by remember { mutableStateOf(false) }

    if (job == null) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { Text("Removed") }
        return
    }
    val files = job.files(manager.outputDirectory)

    LazyColumn(Modifier.fillMaxSize()) {
        item {
            SectionHeader("Status")
            JobRow(job, Modifier.padding(horizontal = 16.dp))
            TextButton(onClick = { FileActions.openUrl(context, job.url) }, modifier = Modifier.padding(start = 8.dp)) {
                Text(job.url, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            job.error?.let { error ->
                SelectionContainer { Text(error, color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(horizontal = 16.dp)) }
            }
            Row(Modifier.padding(start = 8.dp)) {
                if (job.state.isActive) {
                    TextButton(enabled = !job.stopRequested, onClick = { manager.cancel(job.id) }) { Text(if (job.stopRequested) "Stopping…" else "Cancel") }
                } else {
                    TextButton(onClick = { manager.retry(job.id) }) { Text("Retry") }
                    TextButton(onClick = { confirmRemove = true }) { Text("Remove") }
                }
            }
        }
        if (files.isNotEmpty()) {
            item { SectionHeader("Files") }
            items(files, key = { it.path }) { file -> FileRow(model, file, job.id) }
            item {
                Row(Modifier.padding(start = 8.dp)) {
                    if (files.size > 1) TextButton(onClick = { FileActions.share(context, files) }) { Text("Share all") }
                    if ((job.state == JobState.FINISHED || job.state == JobState.CANCELLED) && files.any { it.exists() }) {
                        TextButton(onClick = {
                            model.requestUpload { if (!manager.uploadJobs(listOf(job.id))) manager.message("Nothing left to upload.") }
                        }) { Text(if (files.size > 1) "Upload all" else "Upload") }
                    }
                }
            }
        }
        if (job.uploads.isNotEmpty()) {
            item { SectionHeader("Links") }
            items(job.uploads) { upload -> UploadRow(model, upload) }
        }
        if (job.skipped.isNotEmpty()) {
            item { SectionHeader("Skipped chapters (${job.skipped.size})") }
            items(job.skipped) { Text(it, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(horizontal = 16.dp, vertical = 2.dp)) }
        }
        if (job.log.isNotEmpty()) {
            item { SectionHeader("Log") }
            items(job.log) { line ->
                SelectionContainer {
                    Text(line, style = MaterialTheme.typography.bodySmall, fontFamily = FontFamily.Monospace, fontSize = 9.5.sp, lineHeight = 13.sp, modifier = Modifier.padding(horizontal = 16.dp))
                }
            }
        }
    }

    if (confirmRemove) {
        AlertDialog(
            onDismissRequest = { confirmRemove = false },
            title = { Text("Remove this download?") },
            confirmButton = {
                TextButton(onClick = {
                    confirmRemove = false
                    manager.remove(job.id, deleteFiles = true)
                    model.pop()
                }) { Text("Remove and delete files") }
            },
            dismissButton = {
                TextButton(onClick = {
                    confirmRemove = false
                    manager.remove(job.id, deleteFiles = false)
                    model.pop()
                }) { Text("Remove, keep files") }
            },
        )
    }
}

@Composable
fun FileRow(model: AppViewModel, file: File, jobId: String?) {
    val manager = model.manager
    val context = LocalContext.current
    var reading by remember { mutableStateOf(false) }
    val uploads by manager.uploadStates.collectAsStateWithLifecycle()
    // The upload that carries this file: its own, or a ZIP it was packed into.
    val upload = uploads[file.absolutePath] ?: uploads.values.firstOrNull { file.absolutePath in it.paths }
    val saveCopy = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument(FileActions.mimeType(file))) { target ->
        if (target != null) {
            val name = FileActions.copyName(file)
            manager.message(if (FileActions.copyTo(context, file, target)) "Saved $name" else "Could not save $name")
        }
    }
    Card(
        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
        shape = RoundedCornerShape(16.dp),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceContainerHigh),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.primary.copy(alpha = 0.45f)),
    ) {
        Column(Modifier.padding(14.dp)) {
            Text("SAVED FILE", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.primary)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(FileActions.displayName(file), Modifier.weight(1f), style = MaterialTheme.typography.titleSmall, maxLines = 2, overflow = TextOverflow.Ellipsis)
                val size = if (file.isDirectory) file.walkTopDown().filter { it.isFile }.sumOf { it.length() } else file.length()
                if (file.exists()) Text(Formatter.formatShortFileSize(context, size), style = MaterialTheme.typography.bodySmall)
            }
            if (!file.exists()) {
                Text("Missing", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
                return@Column
            }
            // Slightly smaller labels and gaps, so all four fit on one line on a phone (a folder's "Save as
            // ZIP" and "Upload as ZIP" were cut off at the edge); a very narrow screen still scrolls.
            val small = MaterialTheme.typography.labelMedium
            Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                AssistChip(onClick = {
                    if (FileActions.readerFile(listOf(file)) != null) reading = true
                    else if (!FileActions.open(context, file)) manager.message("No app can open ${file.name}")
                }, label = { Text("Open", style = small) })
                AssistChip(onClick = { FileActions.share(context, listOf(file)) }, label = { Text("Share", style = small) })
                // A folder (separate TXT) is saved and uploaded as one ZIP.
                AssistChip(onClick = { saveCopy.launch(FileActions.copyName(file)) },
                    label = { Text(if (file.isDirectory) "Save as ZIP" else "Save copy", style = small) })
                if (upload?.phase != UploadState.Phase.RUNNING) {
                    AssistChip(onClick = { model.requestUpload { manager.upload(file, jobId) } },
                        label = { Text(if (file.isDirectory) "Upload as ZIP" else "Upload", style = small) })
                }
            }
            upload?.let { state ->
                UploadStatus(
                    model, state,
                    onRetry = { model.requestUpload { if (state.paths.size > 1) manager.retryUpload(state) else manager.upload(file, jobId, state.bookId) } },
                )
            }
        }
    }
    if (reading) LibraryReader(file, model) { reading = false }
}
