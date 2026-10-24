package com.animaldetector.learning

import android.app.Activity
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.ArrayAdapter
import android.widget.TextView

/**
 * Framework-only UI kit — modern dark design (v0.1.7): deep ink
 * background with a soft vertical gradient, rounded surface cards,
 * mint accent, tinted icon chips, big touch targets (>=56dp).
 * No AndroidX / no Material library: everything is GradientDrawable,
 * RippleDrawable and stock widgets.
 */
object Ui {
    val BG_TOP = Color.rgb(14, 17, 22)
    val BG_BOT = Color.rgb(18, 22, 29)
    val BG = BG_BOT
    val SURFACE = Color.rgb(26, 31, 39)
    val SURFACE2 = Color.rgb(18, 22, 29)
    val PANEL = SURFACE
    val STROKE = Color.rgb(38, 45, 56)
    val TEXT = Color.rgb(238, 241, 244)
    val DIM = Color.rgb(154, 165, 177)
    val FAINT = Color.rgb(91, 102, 114)
    val ACCENT = Color.rgb(62, 207, 122)
    val ACCENT_DEEP = Color.rgb(34, 163, 91)
    val ACCENT_2 = Color.rgb(47, 191, 113)
    val BLUE = Color.rgb(66, 165, 245)
    val PURPLE = Color.rgb(179, 157, 245)
    val ORANGE = Color.rgb(255, 183, 77)
    val WARN = Color.rgb(255, 152, 0)
    val ERROR = Color.rgb(239, 83, 80)

    fun Activity.dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    fun Activity.rounded(radiusDp: Int, color: Int, stroke: Int? = STROKE): GradientDrawable =
        GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadius = dp(radiusDp).toFloat()
            setColor(color)
            if (stroke != null) setStroke(dp(1), stroke)
        }

    private fun Activity.ripple(content: GradientDrawable): RippleDrawable {
        val mask = GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadius = content.cornerRadius
            setColor(Color.WHITE)
        }
        return RippleDrawable(ColorStateList.valueOf(0x2EFFFFFF), content, mask)
    }

    fun Activity.modernWindow() {
        window.statusBarColor = BG_TOP
        window.navigationBarColor = BG_BOT
    }

    fun Activity.rootColumn(): Pair<ScrollView, LinearLayout> {
        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(18), dp(20), dp(18), dp(24))
        }
        val scroll = ScrollView(this).apply {
            background = GradientDrawable(
                GradientDrawable.Orientation.TOP_BOTTOM, intArrayOf(BG_TOP, BG_BOT))
            addView(col)
        }
        return scroll to col
    }

    fun Activity.card(): LinearLayout = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        background = rounded(18, SURFACE)
        setPadding(dp(16), dp(14), dp(16), dp(14))
        layoutParams = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply { setMargins(0, dp(7), 0, dp(7)) }
    }

    fun Activity.title(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 24f
        typeface = Typeface.DEFAULT_BOLD
        setTextColor(TEXT)
        setPadding(0, 0, 0, dp(6))
    }

    fun Activity.subtitle(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 14f
        setTextColor(DIM)
        setPadding(0, 0, 0, dp(10))
    }

    fun Activity.sectionTitle(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 17f
        typeface = Typeface.DEFAULT_BOLD
        setTextColor(TEXT)
        setPadding(0, dp(16), 0, dp(6))
    }

    fun Activity.label(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 13f
        typeface = Typeface.DEFAULT_BOLD
        letterSpacing = 0.04f
        setTextColor(DIM)
        setPadding(dp(2), dp(12), 0, dp(5))
    }

    fun Activity.text(text: String, size: Float = 16f, color: Int = TEXT): TextView = TextView(this).apply {
        this.text = text
        textSize = size
        setTextColor(color)
        setLineSpacing(0f, 1.12f)
        setPadding(0, dp(4), 0, dp(4))
    }

    fun Activity.bigButton(text: String, danger: Boolean = false, onClick: () -> Unit): Button =
        Button(this).apply {
            this.text = text
            isAllCaps = false
            textSize = 16f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(if (danger) ERROR else TEXT)
            minHeight = dp(58)
            background = ripple(rounded(16, SURFACE))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { setMargins(0, dp(6), 0, dp(6)) }
            setOnClickListener { onClick() }
        }

    fun Activity.primaryButton(text: String, onClick: () -> Unit): Button = Button(this).apply {
        this.text = text
        isAllCaps = false
        textSize = 16.5f
        typeface = Typeface.DEFAULT_BOLD
        setTextColor(Color.WHITE)
        minHeight = dp(58)
        val grad = GradientDrawable(
            GradientDrawable.Orientation.LEFT_RIGHT, intArrayOf(ACCENT_DEEP, ACCENT_2)
        ).apply { cornerRadius = dp(16).toFloat() }
        background = ripple(grad)
        layoutParams = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply { setMargins(0, dp(8), 0, dp(6)) }
        setOnClickListener { onClick() }
    }

    /** Tinted banner (update notices, hints): rounded, soft colour wash. */
    fun Activity.banner(text: String, fg: Int = BLUE): TextView = TextView(this).apply {
        this.text = text
        textSize = 14.5f
        typeface = Typeface.DEFAULT_BOLD
        setTextColor(fg)
        setPadding(dp(14), dp(11), dp(14), dp(11))
        background = rounded(14, Color.argb(36, Color.red(fg), Color.green(fg), Color.blue(fg)),
            Color.argb(90, Color.red(fg), Color.green(fg), Color.blue(fg)))
        layoutParams = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply { setMargins(0, dp(7), 0, dp(7)) }
    }

    /** Home-screen navigation row: tinted icon chip + title + subtitle + chevron. */
    fun Activity.navItem(
        glyph: String, chip: Int, titleText: String, subText: String, onClick: () -> Unit
    ): LinearLayout {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = ripple(rounded(16, SURFACE))
            setPadding(dp(12), dp(11), dp(12), dp(11))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { setMargins(0, dp(5), 0, dp(5)) }
            isClickable = true
            setOnClickListener { onClick() }
        }
        val chipView = TextView(this).apply {
            text = glyph
            textSize = 19f
            gravity = Gravity.CENTER
            setTextColor(chip)
            background = rounded(12, Color.argb(38, Color.red(chip), Color.green(chip), Color.blue(chip)), null)
            layoutParams = LinearLayout.LayoutParams(dp(42), dp(42))
        }
        row.addView(chipView)
        val texts = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(12), 0, dp(6), 0)
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        }
        texts.addView(TextView(this).apply {
            text = titleText; textSize = 16f; typeface = Typeface.DEFAULT_BOLD; setTextColor(TEXT)
        })
        texts.addView(TextView(this).apply {
            text = subText; textSize = 12.5f; setTextColor(DIM)
        })
        row.addView(texts)
        row.addView(TextView(this).apply {
            text = "›"; textSize = 22f; setTextColor(FAINT)
        })
        return row
    }

    /** Small stat block for the home status card: big number + caption. */
    fun Activity.stat(value: String, caption: String): LinearLayout {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = rounded(12, SURFACE2)
            setPadding(dp(11), dp(8), dp(11), dp(8))
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
                .apply { setMargins(dp(4), dp(4), dp(4), 0) }
        }
        box.addView(TextView(this).apply {
            text = value; textSize = 18f; typeface = Typeface.DEFAULT_BOLD; setTextColor(TEXT)
        })
        box.addView(TextView(this).apply {
            text = caption; textSize = 11.5f; setTextColor(DIM)
        })
        return box
    }

    fun Activity.input(hint: String, value: String = "", password: Boolean = false): EditText = EditText(this).apply {
        this.hint = hint
        setText(value)
        textSize = 16f
        minHeight = dp(54)
        setTextColor(TEXT)
        setHintTextColor(FAINT)
        background = rounded(14, SURFACE2)
        setPadding(dp(14), 0, dp(14), 0)
        if (password) inputType = android.text.InputType.TYPE_CLASS_TEXT or
            android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD
        layoutParams = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        )
    }

    fun Activity.spinner(items: List<String>, selected: Int = 0): Spinner = Spinner(this).apply {
        adapter = ArrayAdapter(
            this@apply.context, android.R.layout.simple_spinner_dropdown_item, items
        )
        if (selected in items.indices) setSelection(selected)
        background = rounded(14, SURFACE)
        setPadding(dp(10), 0, dp(6), 0)
        layoutParams = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, dp(54)
        ).apply { setMargins(0, dp(2), 0, dp(2)) }
    }

    fun View.statusDot(color: Int): View = View(context).apply {
        val size = (11 * resources.displayMetrics.density).toInt()
        layoutParams = LinearLayout.LayoutParams(size, size).apply {
            gravity = Gravity.CENTER_VERTICAL
            setMargins(0, 0, size / 2, 0)
        }
        background = GradientDrawable().apply {
            shape = GradientDrawable.OVAL
            setColor(color)
        }
    }
}
