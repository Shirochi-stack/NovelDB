package com.shirochi.npia.app.ui

import android.content.ClipboardManager
import android.content.Context
import androidx.compose.foundation.Image
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.Placeholder
import androidx.compose.ui.text.PlaceholderVerticalAlign
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.foundation.text.InlineTextContent
import androidx.compose.foundation.text.appendInlineContent
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import com.shirochi.npia.app.R
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.shirochi.npia.app.AppViewModel
import com.shirochi.npia.app.Route
import com.shirochi.npia.app.model.SourceInfo
import com.shirochi.npia.app.model.SourceOptionGroup
import com.shirochi.npia.app.model.editRunSettings
import com.shirochi.npia.core.AppSettings
import com.shirochi.npia.core.ChapterRangeText
import com.shirochi.npia.core.EngineSettings
import com.shirochi.npia.core.ImageFormat
import com.shirochi.npia.core.OcrModels
import com.shirochi.npia.core.OutputFormat
import com.shirochi.npia.core.SharedSettings
import com.shirochi.npia.core.SiteOptOuts
import com.shirochi.npia.core.SourceId
import com.shirochi.npia.sources.SourceCatalog

/**
 * One entry point for every source: paste URLs, see which source handles them, and adjust only
 * the options that matter for it before queueing (iOS `AddURLView`).
 */
@Composable
fun AddScreen(model: AppViewModel, onQueued: () -> Unit) {
    val manager = model.manager
    val settings by manager.settings.collectAsStateWithLifecycle()
    val context = LocalContext.current
    var text by rememberSaveable { mutableStateOf("") }

    LaunchedEffect(model.sharedText) {
        val shared = model.sharedText ?: return@LaunchedEffect
        model.sharedText = null
        val found = SourceInfo.extractUrls(shared).ifEmpty { listOfNotNull(SourceInfo.parseUrl(shared)) }
        if (found.isNotEmpty()) text = (text.lines().filter { it.isNotBlank() } + found).distinct().joinToString("\n")
    }

    val cart by model.cart.items.collectAsStateWithLifecycle()
    val typed = SourceInfo.entries(text)
    val entries = typed + cart.mapNotNull { SourceInfo.entry(it.url) }.filter { cartEntry ->
        typed.none { it.url == cartEntry.url }
    }
    // A link is downloadable when any enabled site engine can try it: the script engines (novel-downloader
    // rules, WebToEpub) try sites that no list names, since WebToEpub also recognises some sites by their page.
    val supported = entries.filter { SourceCatalog.resolve(it.url, settings.engines) != null }
    val source = supported.firstOrNull()?.let { SourceCatalog.adapterFor(it.url)?.id }

    // The desktop download options, saved as they change (npia keeps its own values like the
    // desktop main window; other sources share the external downloader's).
    val run = source?.let(settings::effective) ?: settings.shared
    fun edit(change: (SharedSettings) -> SharedSettings) = manager.updateSettings { it.editRunSettings(source, change) }

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(bottom = 16.dp)) {
        OutlinedTextField(
            value = text,
            onValueChange = { text = it },
            label = { Text("Novel URL and optional chapters (one per line)") },
            supportingText = { Text("Add 4, 4-7 or 4,7 after a URL for that download.") },
            minLines = 1,
            maxLines = 5,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
            modifier = Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, top = 8.dp),
        )
        Row(Modifier.padding(horizontal = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            TextButton(onClick = {
                clipboardText(context)?.let { clip ->
                    val found = SourceInfo.extractUrls(clip).ifEmpty { listOf(clip.trim()) }
                    text = (text.lines().filter { it.isNotBlank() } + found).joinToString("\n")
                }
            }) { Text("Paste") }
            if (text.isNotEmpty()) TextButton(onClick = { text = "" }) { Text("Clear") }
        }
        LinkCartRow(cart.size) { model.push(com.shirochi.npia.app.Route.LinkCart) }
        DetectionSummary(entries.map { it.url }, settings.engines)

        CompactHeader("Format")
        FormatChips(run.formats) { f -> edit { it.copy(formats = f) } }
        if (OutputFormat.FOLDER in run.formats || OutputFormat.ZIP in run.formats) {
            val webtoon = settings.images.webtoonExport
            CompactHeader("Image layout")
            ChipFlow {
                ToggleChip("Manga", !webtoon) {
                    manager.updateSettings { it.copy(images = it.images.copy(webtoonExport = false)) }
                }
                ToggleChip("Webtoon", webtoon) {
                    manager.updateSettings { it.copy(images = it.images.copy(webtoonExport = true)) }
                }
            }
            if (webtoon) {
                TextButton(onClick = { model.push(Route.Stitching) }) { Text("Stitching settings") }
            }
        }
        if (OutputFormat.TXT in run.formats) {
            ChipFlow { ToggleChip("Separate TXT files", run.separateTxt) { v -> edit { it.copy(separateTxt = v) } } }
        }

        CompactHeader("Download")
        FieldFlow {
            FieldGroup {
                MiniLabel("Threads")
                MiniStepper(run.threads, 1..16) { v -> edit { it.copy(threads = v) } }
            }
            FieldGroup {
                MiniLabel("Image Workers")
                MiniStepper(run.imageWorkers, 1..16) { v -> edit { it.copy(imageWorkers = v) } }
            }
        }
        FieldFlow {
            FieldGroup {
                MiniLabel("Rate Limiting")
                MiniLabel("Min")
                MiniNumberField(formatNumber(run.intervalMin), "0", decimal = true) { t ->
                    t.trim().replace(',', '.').toDoubleOrNull()?.takeIf { it >= 0 }?.let { v -> edit { it.copy(intervalMin = v) } }
                }
                MiniLabel("Max")
                MiniNumberField(formatNumber(run.intervalMax), "0", decimal = true) { t ->
                    t.trim().replace(',', '.').toDoubleOrNull()?.takeIf { it >= 0 }?.let { v -> edit { it.copy(intervalMax = v) } }
                }
                MiniLabel("s")
            }
        }
        FieldFlow {
            // One box each, typed like pages in a print dialog (4 or 4-7), so both fit on a row.
            FieldGroup {
                MiniLabel("Chapter range")
                MiniRangeField(run.rangeFrom, run.rangeTo, run.rangeList, "all, 4-7, 4,7") { typed ->
                    edit { it.copy(rangeFrom = typed.from, rangeTo = typed.to, rangeList = typed.list) }
                }
            }
            FieldGroup {
                ToggleChip("Auto purchase", run.autoPurchase) { v -> edit { it.copy(autoPurchase = v) } }
                MiniRangeField(run.purchaseFrom, run.purchaseTo, run.purchaseList, "4, 4-7, 4,7", enabled = run.autoPurchase) { typed ->
                    edit { it.copy(purchaseFrom = typed.from, purchaseTo = typed.to, purchaseList = typed.list) }
                }
            }
        }
        if (run.autoPurchase) {
            Text(
                if (run.purchaseRange == null) "Auto purchase needs its chapters, such as 4, 4-7 or 4,7."
                else "Locked chapters ${ChapterRangeText.named(run.purchaseFrom, run.purchaseTo, run.purchaseList)} are unlocked with free tickets first (a gift, then wait-for-free). Never pays. kpage only for now.",
                style = MaterialTheme.typography.bodySmall,
                color = if (run.purchaseRange == null) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(horizontal = 16.dp),
            )
        }
        ChipFlow {
            ToggleChip("Skip paid", run.skipPaid) { v -> edit { it.copy(skipPaid = v) } }
            ToggleChip("Number chapters", run.numberChapters) { v -> edit { it.copy(numberChapters = v) } }
            ToggleChip("Generate on stop", run.generateOnStop) { v -> edit { it.copy(generateOnStop = v) } }
            ToggleChip("Use Cache", run.useCache) { v -> edit { it.copy(useCache = v) } }
            ToggleChip("Cache Images", run.cacheImages) { v -> edit { it.copy(cacheImages = v) } }
            // The npia chips stay in place whatever is typed, so they can be set before a link is pasted.
            ToggleChip("Download Author Notices", settings.npia.includeNotices) { v ->
                manager.updateSettings { it.copy(npia = it.npia.copy(includeNotices = v)) }
            }
            ToggleChip("Browser fallback", settings.npia.useBrowserFallback) { v ->
                manager.updateSettings { it.copy(npia = it.npia.copy(useBrowserFallback = v)) }
            }
        }

        // npia's own options are the two chips above.
        if (source != null && source != SourceId.NPIA) {
            SourceOptions(source, settings) { next ->
                manager.updateSettings { it.copy(sources = next.sources, images = next.images, npia = next.npia) }
            }
        }

        Button(
            onClick = {
                manager.enqueueEntries(supported) { manager.settings.value }
                model.cart.removeAll(supported.map { it.url })
                text = ""
                onQueued()
            },
            enabled = supported.isNotEmpty(),
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp),
        ) {
            Image(painterResource(R.drawable.halgakos_download), contentDescription = null, modifier = Modifier.size(24.dp))
            Spacer(Modifier.width(8.dp))
            Text(if (supported.size > 1) "Download ${supported.size} books" else "Download")
        }
    }
}

/** One row for the link cart; the books are listed on their own screen so Download stays in reach. */
@Composable
private fun LinkCartRow(count: Int, onOpen: () -> Unit) {
    if (count == 0) return
    Row(
        Modifier.fillMaxWidth().clickable(onClick = onOpen).padding(horizontal = 16.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Image(painterResource(R.drawable.halgakos_cart), contentDescription = null, modifier = Modifier.size(36.dp))
        Spacer(Modifier.width(12.dp))
        Column {
            Text("Link cart ($count)")
            Text("Books from the Catalog tab; Download queues them too", style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
    HorizontalDivider()
}

/** The books in the link cart, each removable. Without a `topBar` (the wide screen's panel) the caller shows Clear cart. */
@Composable
fun LinkCartScreen(model: AppViewModel, topBar: TopBarState?) {
    val items by model.cart.items.collectAsStateWithLifecycle()
    LaunchedEffect(topBar) {
        topBar?.actions = {
            TextButton(onClick = { model.cart.clear(); model.pop() }) { Text("Clear cart") }
        }
    }
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(start = 16.dp, end = 4.dp, top = 4.dp, bottom = 16.dp)) {
        if (items.isEmpty()) {
            // The card buttons' artwork, inline in the sentence.
            Text(
                buildAnnotatedString {
                    append("The cart is empty. Tap the ")
                    appendInlineContent("download", "download")
                    append(" button on a card in the Catalog tab to add a book.")
                },
                inlineContent = mapOf("download" to InlineTextContent(Placeholder(1.6.em, 1.6.em, PlaceholderVerticalAlign.TextCenter)) {
                    Image(painterResource(R.drawable.halgakos_download), contentDescription = null, modifier = Modifier.fillMaxSize())
                }),
                style = MaterialTheme.typography.bodyMedium,
            )
        }
        items.forEach { item ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(item.title.ifBlank { item.url }, style = MaterialTheme.typography.bodyMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(
                        listOf(item.source, com.shirochi.npia.core.bareHost(item.url)).filter { it.isNotBlank() }.joinToString(" \u00B7 "),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                IconButton(onClick = { model.cart.remove(item.url) }) { Icon(Icons.Filled.Close, contentDescription = "Remove from cart") }
            }
        }
    }
}

/** A section title with less space than `SectionHeader`. */
@Composable
private fun CompactHeader(title: String) {
    Text(
        title,
        style = MaterialTheme.typography.titleSmall,
        color = MaterialTheme.colorScheme.primary,
        modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = 10.dp, bottom = 2.dp),
    )
}

@Composable
private fun DetectionSummary(urls: List<String>, engines: EngineSettings) {
    if (urls.isEmpty()) {
        Footnote("Paste a book page or chapter list URL. The source is detected automatically. You can also share a link to NovelDB from your browser.")
        return
    }
    val unsupported = urls.filter { SourceCatalog.resolve(it, engines) == null }
    // No site list names these, so only the script engines will try them.
    val unlisted = urls.filter { it !in unsupported && SourceCatalog.adapterFor(it) == null }
    if (unsupported.isEmpty() && unlisted.isEmpty()) return
    Column(Modifier.padding(horizontal = 16.dp)) {
        unsupported.forEach { url ->
            Text(
                if (SiteOptOuts.matches(url)) "\u2717 ${SiteOptOuts.MESSAGE}"
                else "\u2717 Not supported: ${com.shirochi.npia.core.bareHost(url).ifEmpty { url }}",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.error,
            )
        }
        unlisted.forEach { url ->
            Text(
                "? ${com.shirochi.npia.core.bareHost(url).ifEmpty { url }} is on no engine's site list; the site engines will still try it",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/** Per-source option groups as compact chips (shared with the settings screens). */
@Composable
fun SourceOptions(source: SourceId, draft: AppSettings, onChange: (AppSettings) -> Unit) {
    val groups = SourceInfo.groups(source)
    if (groups.isEmpty()) return
    Text(
        "${source.raw} options",
        style = MaterialTheme.typography.titleSmall,
        color = MaterialTheme.colorScheme.primary,
        modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = 10.dp, bottom = 2.dp),
    )
    val s = draft.sources
    ChipFlow {
        for (group in groups) {
            when (group) {
                SourceOptionGroup.NPIA -> {
                    ToggleChip("Download Author Notices", draft.npia.includeNotices) { onChange(draft.copy(npia = draft.npia.copy(includeNotices = it))) }
                    ToggleChip("Browser fallback", draft.npia.useBrowserFallback) { onChange(draft.copy(npia = draft.npia.copy(useBrowserFallback = it))) }
                }
                SourceOptionGroup.KPAGE -> {
                    ToggleChip("Skip last page", s.kpage.skipLastPage) { onChange(draft.copy(sources = s.copy(kpage = s.kpage.copy(skipLastPage = it)))) }
                    ToggleChip("Keep filler", s.kpage.keepFiller) { onChange(draft.copy(sources = s.copy(kpage = s.kpage.copy(keepFiller = it)))) }
                    ToggleChip("Dedupe images", s.kpage.dedupeImages) { onChange(draft.copy(sources = s.copy(kpage = s.kpage.copy(dedupeImages = it)))) }
                    // Novels served as page images: their text pages are read into text.
                    ToggleChip("OCR novel pages", s.kpage.ocrPages) { onChange(draft.copy(sources = s.copy(kpage = s.kpage.copy(ocrPages = it)))) }
                    if (s.kpage.ocrPages) {
                        ToggleChip("Remove title card", s.kpage.ocrTitleCard) { onChange(draft.copy(sources = s.copy(kpage = s.kpage.copy(ocrTitleCard = it)))) }
                    }
                }
                SourceOptionGroup.NTK_COVER ->
                    ToggleChip("Prefer source cover", s.ntkNpiaCover) { onChange(draft.copy(sources = s.copy(ntkNpiaCover = it))) }
                SourceOptionGroup.KOBO_LAYOUT ->
                    ToggleChip("Horizontal Japanese text", s.koboHorizontalLayout) { onChange(draft.copy(sources = s.copy(koboHorizontalLayout = it))) }
            }
        }
    }
    if (SourceOptionGroup.KPAGE in groups && s.kpage.ocrPages) {
        val custom = s.kpage.ocrCustomModel.isNotBlank()
        MiniLabel("OCR model (downloads on first use)", Modifier.padding(start = 16.dp, top = 4.dp))
        ChipFlow {
            for (key in OcrModels.KEYS) {
                ToggleChip(OcrModels.label(key), !custom && s.kpage.ocrModel == key, enabled = !custom) {
                    onChange(draft.copy(sources = s.copy(kpage = s.kpage.copy(ocrModel = key))))
                }
            }
        }
        FieldFlow {
            FieldGroup {
                MiniLabel("Custom model id")
                MiniTextField(s.kpage.ocrCustomModel, "Hugging Face owner/name") {
                    onChange(draft.copy(sources = s.copy(kpage = s.kpage.copy(ocrCustomModel = it))))
                }
            }
        }
    }
    if (SourceOptionGroup.KPAGE in groups && s.kpage.dedupeImages) {
        FieldFlow {
            FieldGroup {
                MiniLabel("Leading images to compare")
                MiniStepper(s.kpage.dedupeLeadingImages, 1..10) { onChange(draft.copy(sources = s.copy(kpage = s.kpage.copy(dedupeLeadingImages = it)))) }
            }
        }
    }
}

private fun clipboardText(context: Context): String? {
    val clipboard = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
    return clipboard.primaryClip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(context)?.toString()?.takeIf { it.isNotBlank() }
}
