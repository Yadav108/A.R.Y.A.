package com.arya.phone

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.service.quicksettings.TileService
import android.service.voice.VoiceInteractionService
import android.service.voice.VoiceInteractionSession
import android.service.voice.VoiceInteractionSessionService
import android.speech.RecognitionService
import android.speech.SpeechRecognizer
import android.widget.RemoteViews

private fun talkIntent(ctx: Context) = Intent(ctx, TalkActivity::class.java)
    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)

/** Quick Settings tile "Talk to ARYA" (pull down the shade, tap). */
class TalkTile : TileService() {
    override fun onClick() {
        super.onClick()
        if (Build.VERSION.SDK_INT >= 34) {
            startActivityAndCollapse(PendingIntent.getActivity(this, 0, talkIntent(this), PendingIntent.FLAG_IMMUTABLE))
        } else {
            @Suppress("DEPRECATION")
            startActivityAndCollapse(talkIntent(this))
        }
    }
}

/** Home-screen widget: one tap to talk. */
class TalkWidget : AppWidgetProvider() {
    override fun onUpdate(ctx: Context, manager: AppWidgetManager, ids: IntArray) {
        val tap = PendingIntent.getActivity(ctx, 0, talkIntent(ctx), PendingIntent.FLAG_IMMUTABLE)
        for (id in ids) {
            val views = RemoteViews(ctx.packageName, R.layout.widget_talk)
            views.setOnClickPendingIntent(R.id.widget_talk, tap)
            manager.updateAppWidget(id, views)
        }
    }
}

// ── Android's assistant (Settings → Apps → Default apps → Digital assistant app → ARYA) ────────────────────────
// Long-pressing the power button (or the earbuds' assistant gesture) then opens the Talk screen.

class AssistService : VoiceInteractionService()

class AssistSessionService : VoiceInteractionSessionService() {
    override fun onNewSession(args: Bundle?): VoiceInteractionSession = AssistSession(this)
}

/** Opened over another app: the Talk panel slides up over it, and Android hands ARYA that app's screen (text only,
 *  when "Use text from screen" is on in the digital-assistant settings) for "what does this say?" (ScreenContext.kt).
 *  The session draws nothing itself (UI off), so it never covers the panel; it ends once the screen has arrived. */
class AssistSession(ctx: Context) : VoiceInteractionSession(ctx) {
    private val ui = android.os.Handler(android.os.Looper.getMainLooper())
    private val end = Runnable { hide() }

    override fun onCreate() {
        super.onCreate()
        setUiEnabled(false)
    }

    override fun onShow(args: Bundle?, showFlags: Int) {
        super.onShow(args, showFlags)
        ScreenContext.clear()
        val withScreen = showFlags and SHOW_WITH_ASSIST != 0
        startAssistantActivity(Intent(context, TalkActivity::class.java).putExtra(TalkActivity.EXTRA_ASSIST, true))
        ui.postDelayed(end, if (withScreen) 4000L else 0L)            // the screen comes a moment later (or never)
    }

    @Deprecated("Deprecated in Java")
    @Suppress("DEPRECATION")
    override fun onHandleAssist(data: Bundle?, structure: android.app.assist.AssistStructure?,
                                content: android.app.assist.AssistContent?) {
        if (structure != null) {
            val pkg = structure.activityComponent?.packageName
            val app = try {
                pkg?.let { context.packageManager.getApplicationLabel(context.packageManager.getApplicationInfo(it, 0)).toString() }
            } catch (e: Exception) { null } ?: "an app"
            if (pkg != context.packageName) {                          // never ARYA's own screen
                ScreenContext.set(app, (0 until structure.windowNodeCount).map {
                    ViewNodeAdapter(structure.getWindowNodeAt(it).rootViewNode) })
            }
        }
        ui.removeCallbacks(end)
        hide()
    }

    override fun onHide() {
        ui.removeCallbacks(end)
        super.onHide()
    }
}

/** Android's view tree as ScreenContext.Node; password fields are flagged so they are never read. */
private class ViewNodeAdapter(private val n: android.app.assist.AssistStructure.ViewNode) : ScreenContext.Node {
    override val text: String? get() = n.text?.toString()
    override val hint: String? get() = n.hint
    override val isPassword: Boolean get() {
        val type = n.inputType
        val cls = type and android.text.InputType.TYPE_MASK_CLASS
        val variation = type and android.text.InputType.TYPE_MASK_VARIATION
        return (cls == android.text.InputType.TYPE_CLASS_TEXT && variation in setOf(
            android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD, android.text.InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD,
            android.text.InputType.TYPE_TEXT_VARIATION_WEB_PASSWORD)) ||
            (cls == android.text.InputType.TYPE_CLASS_NUMBER &&
                variation == android.text.InputType.TYPE_NUMBER_VARIATION_PASSWORD)
    }
    override val children: List<ScreenContext.Node> get() = (0 until n.childCount).map { ViewNodeAdapter(n.getChildAt(it)) }
}

/** Android requires an assistant to name a speech recognizer; ARYA's listening happens on the laptop, so other
 *  apps asking this one to recognise speech are told it isn't available. */
class AssistRecognitionService : RecognitionService() {
    override fun onStartListening(intent: Intent?, listener: Callback?) {
        listener?.error(SpeechRecognizer.ERROR_CLIENT)
    }
    override fun onStopListening(listener: Callback?) {}
    override fun onCancel(listener: Callback?) {}
}
