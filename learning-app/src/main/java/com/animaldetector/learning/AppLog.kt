package com.animaldetector.learning

import android.content.Context
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * The app's own log (v0.4.5) — the "way to get logs" the owner
 * asked for. The app previously kept no record of anything, so a
 * freeze or a failed check left nothing to look at.
 *
 * One file in the app's private storage (app-log.txt), appended by
 * [log] from any thread, holding ONLY operational lines: app
 * starts, teach checks (with question counts), picture requests,
 * answers sent/failed, plain-language errors, and crashes (via
 * [installCrashHandler]). NEVER picture bytes, pairing tokens,
 * broker passwords or message payloads — counts and outcomes only.
 *
 * The file is capped: once it grows past [MAX_BYTES] it is
 * rewritten with its newest tail, so it can never fill the phone.
 * Settings offers "Share app log", which sends the tail as text —
 * no storage permission, no file provider.
 *
 * Every entry point swallows its own failures: logging must never
 * break the app it describes.
 */
object AppLog {
    private const val FILE_NAME = "app-log.txt"
    private const val MAX_BYTES = 256 * 1024
    private const val KEEP_BYTES = 128 * 1024
    private const val SHARE_CHARS = 60_000

    @Volatile private var logFile: File? = null
    private val lock = Any()
    private val stamp = SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US)

    fun init(context: Context) {
        if (logFile != null) return
        try {
            logFile = File(context.applicationContext.filesDir, FILE_NAME)
        } catch (e: Exception) {
            // No log file, no log — the app runs exactly as before.
        }
    }

    fun log(tag: String, message: String) {
        val file = logFile ?: return
        try {
            val line = "${stamp.format(Date())} [$tag] $message\n"
            synchronized(lock) {
                file.appendText(line)
                if (file.length() > MAX_BYTES) {
                    val bytes = file.readBytes()
                    val tail = bytes.copyOfRange(bytes.size - KEEP_BYTES, bytes.size)
                    // Start the kept tail at a line boundary.
                    var start = 0
                    while (start < tail.size && tail[start] != '\n'.code.toByte()) start++
                    file.writeBytes(tail.copyOfRange(
                        if (start < tail.size) start + 1 else 0, tail.size))
                }
            }
        } catch (e: Exception) {
            // Deliberately silent: a log failure is not an app failure.
        }
    }

    /** Record uncaught crashes in the log, then let the previous
     *  handler do its usual work (the process still ends the same
     *  way it always did). */
    fun installCrashHandler() {
        try {
            val previous = Thread.getDefaultUncaughtExceptionHandler()
            if (previous != null && previous.javaClass.name.contains("AppLog")) return
            Thread.setDefaultUncaughtExceptionHandler { thread, error ->
                log("crash",
                    "uncaught on ${thread.name}: ${error.javaClass.simpleName}: " +
                        (error.message ?: "") + "\n" +
                        error.stackTraceToString().take(4_000))
                previous?.uncaughtException(thread, error)
            }
        } catch (e: Exception) {
            // Same rule: never break the app over its log.
        }
    }

    /** The newest part of the log, for the Settings share sheet. */
    fun readForShare(): String {
        val file = logFile ?: return "No log yet."
        return try {
            val text = file.readText()
            if (text.isBlank()) "The log is empty."
            else text.takeLast(SHARE_CHARS)
        } catch (e: Exception) {
            "The log couldn't be read."
        }
    }
}
