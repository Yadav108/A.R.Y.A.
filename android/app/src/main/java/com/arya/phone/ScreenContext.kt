package com.arya.phone

/** What was on the screen when ARYA was opened with the assistant gesture (Launchers.kt: AssistSession), so you
 *  can ask "what does this say?", "summarise this", "who sent this?" over any app, like Google's assistant.
 *
 *  Privacy: the text stays on the phone. The laptop is told only the app's name; it asks for the text (and the
 *  phone sends it) only when what you said turns out to be about the screen (arya/server/phone.py /api/screen).
 *  Without the laptop, the offline brain answers on the phone, and "read this to me" needs no model at all.
 *  Password fields are never read; apps that hide their screen from assistants (FLAG_SECURE: banking, …) give
 *  nothing. The screen is forgotten after 5 minutes, or when you tap ✕ on the "Screen: …" chip.
 *
 *  This file is the pure part (tested in ScreenContextTest). */
object ScreenContext {
    const val KEEP_MS = 5 * 60 * 1000L
    const val MAX_CHARS = 8000
    const val BRAIN_CHARS = 1500                   // the offline brain's room for it (1280 tokens in all)

    data class Screen(val app: String, val text: String, val atMs: Long)

    /** One node of the screen's view tree (AssistStructure.ViewNode on a phone; plain objects in tests). */
    interface Node {
        val text: String?
        val hint: String?
        val isPassword: Boolean
        val children: List<Node>
    }

    @Volatile private var current: Screen? = null
    /** The Talk panel's "Screen: …" chip; the screen arrives a moment after the panel opens. */
    @Volatile var listener: (() -> Unit)? = null

    fun set(app: String, root: List<Node>, now: Long = System.currentTimeMillis()) {
        val text = flatten(root)
        current = Screen(app.trim().ifEmpty { "an app" }.take(60), text, now)
        listener?.invoke()
    }

    fun clear() { current = null; listener?.invoke() }

    /** The screen captured within the last 5 minutes, or null. */
    fun fresh(now: Long = System.currentTimeMillis()): Screen? =
        current?.takeIf { now - it.atMs in 0..KEEP_MS }

    /** The screen's text in screen order, one line per piece, repeats removed, passwords never. */
    fun flatten(roots: List<Node>): String {
        val seen = LinkedHashSet<String>()
        var size = 0
        fun walk(n: Node) {
            if (size >= MAX_CHARS) return
            if (!n.isPassword) {
                val t = n.text?.replace(Regex("\\s+"), " ")?.trim().orEmpty()
                if (t.isNotEmpty() && seen.add(t)) size += t.length + 1
            }
            for (c in n.children) walk(c)
        }
        roots.forEach { walk(it) }
        return seen.joinToString("\n").take(MAX_CHARS)
    }

    // ── What you said: about the screen? (mirrors arya/tools/screen.py: wants_phone_screen) ───────────────────

    private const val LEAD = "^\\W*(?:(?:hey|ok|okay|please|arya|nj|so|and|can you|could you)\\W+)*"
    private val SCREEN = Regex("(?i)\\b(?:on|in) (?:my|the) (?:screen|display)\\b|\\bmy screen\\b|" +
        "\\bwhat am i (?:looking at|seeing)\\b")
    private val THIS = Regex("(?i)$LEAD(?:what(?:'s| is| are| does| do)|who(?:'s| is| sent| wrote)?|explain|summari[sz]e|" +
        "translate|read|check|tell me about|help me (?:with|understand)|what do you (?:think|make) of)\\b.{0,25}" +
        "\\b(?:this|these)\\b.{0,30}$|\\bwhat does (?:it|that) (?:say|mean)\\b|" +
        "^\\W*(?:please\\W+)?(?:summari[sz]e|translate|read) (?:it|that)\\b")
    private val READ_ALOUD = Regex("(?i)$LEAD(?:read)\\s+(?:this|it|that|my screen|the screen|the page|the message)" +
        "(?:\\s+(?:out|aloud|out loud|to me|for me))*\\W*$")

    fun about(text: String): Boolean = SCREEN.containsMatchIn(text) || THIS.containsMatchIn(text.trim())

    /** "Read this to me": the phone reads the screen out itself — no laptop or model needed. */
    fun readAloud(text: String): Boolean = READ_ALOUD.containsMatchIn(text.trim())

    /** What to say for "read this": the first part of the screen, as sentences. */
    fun spoken(s: Screen, max: Int = 900): String {
        val lines = s.text.lines().map { it.trim() }.filter { it.length > 1 }
        val out = StringBuilder()
        for (l in lines) {
            if (out.length + l.length > max) break
            out.append(l).append(if (l.last() in ".!?") " " else ". ")
        }
        return out.toString().trim().ifEmpty { "There's no text on that screen that I can read." }
    }
}
