package com.animaldetector.learning

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.os.Build
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsets
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.Switch
import android.widget.ArrayAdapter
import android.widget.TextView

/**
 * Framework-only UI kit — v0.4.0 redesign (REDESIGN-DESIGN.md §A):
 * the HA add-on panel's palette (dark warm browns, terracotta
 * primary, amber accents) + Inter, laid out in the mockup's language
 * (dashboard cards, chunky rounded buttons, bottom tab bar). No
 * AndroidX / no Material library: everything is GradientDrawable,
 * RippleDrawable, stock widgets, subset Inter from assets, and
 * Lucide VectorDrawables loaded BY NAME (the manual pipeline
 * generates no R.java — see [iconRes]).
 *
 * Palette tokens are the single source of truth; activities never
 * name a colour or a typeface directly.
 */
object Ui {
    // -- Palette (REDESIGN-DESIGN.md §A.1; HA panel = source of truth)
    val BG = Color.rgb(0x13, 0x11, 0x10)            // #131110 window background
    val BG2 = Color.rgb(0x1e, 0x1a, 0x15)           // #1e1a15 tab bar, tiles, inputs
    val CARD = Color.rgb(0x27, 0x22, 0x1b)          // #27221b cards, rows
    val STROKE = Color.rgb(0x3a, 0x33, 0x2a)        // #3A332A (derived warm edge)
    val PRIMARY = Color.rgb(0xd9, 0x77, 0x57)       // #d97757 terracotta
    val PRIMARY_DEEP = Color.rgb(0xb8, 0x5c, 0x3e)  // #B85C3E (derived gradient start)
    val AMBER = Color.rgb(0xe8, 0xa3, 0x3d)         // #e8a33d accent
    val AMBER_LIGHT = Color.rgb(0xf0, 0xb9, 0x5c)   // #f0b95c warning / highlights
    val TEXT = Color.rgb(0xf3, 0xec, 0xdc)          // #f3ecdc primary text
    val DIM = Color.rgb(0xa8, 0x9e, 0x8c)           // #a89e8c secondary text
    val FAINT = Color.rgb(0x6e, 0x65, 0x57)         // #6E6557 (derived tertiary)
    val SUCCESS = Color.rgb(0x7b, 0xc4, 0x7f)       // #7bc47f
    val ERROR = Color.rgb(0xe8, 0x8a, 0x75)         // #e88a75
    val MINT = Color.rgb(0x63, 0xe6, 0xa4)          // #63e6a4 paired dot
    val WARN = AMBER_LIGHT

    /** Tinted-wash formula shared by banners, chips, pills, icon chips. */
    fun wash(color: Int, alpha: Int): Int =
        Color.argb(alpha, Color.red(color), Color.green(color), Color.blue(color))

    // -- Inter (subset statics in assets/fonts; REDESIGN-DESIGN.md §A.2)

    object Fonts {
        @Volatile private var regular: Typeface? = null
        @Volatile private var semiBold: Typeface? = null
        @Volatile private var bold: Typeface? = null

        private fun load(context: Context, path: String): Typeface? =
            try {
                Typeface.createFromAsset(context.assets, path)
            } catch (e: Exception) {
                null // a font must never crash the app; DEFAULT takes over
            }

        private fun ensure(context: Context) {
            if (regular != null) return
            synchronized(this) {
                if (regular != null) return
                regular = load(context, "fonts/Inter-Regular.ttf") ?: Typeface.DEFAULT
                semiBold = load(context, "fonts/Inter-SemiBold.ttf") ?: Typeface.DEFAULT_BOLD
                bold = load(context, "fonts/Inter-Bold.ttf") ?: Typeface.DEFAULT_BOLD
            }
        }

        fun regular(context: Context): Typeface {
            ensure(context); return regular!!
        }

        fun semiBold(context: Context): Typeface {
            ensure(context); return semiBold!!
        }

        fun bold(context: Context): Typeface {
            ensure(context); return bold!!
        }
    }

    fun Activity.dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    /** Drawable id by name (no R.java in the manual pipeline). */
    fun Activity.iconRes(name: String): Int =
        resources.getIdentifier(name, "drawable", packageName)

    /** A Lucide drawable tinted [color] and bound to [sizeDp]. */
    fun Activity.tintedDrawable(iconRes: Int, color: Int, sizeDp: Int): Drawable? {
        val base = try {
            @Suppress("DEPRECATION") getDrawable(iconRes)
        } catch (e: Exception) {
            null
        } ?: return null
        val d = base.mutate()
        d.setTint(color)
        d.setBounds(0, 0, dp(sizeDp), dp(sizeDp))
        return d
    }

    fun Activity.iconView(iconRes: Int, color: Int, sizeDp: Int): ImageView =
        ImageView(this).apply {
            setImageDrawable(tintedDrawable(iconRes, color, sizeDp))
            layoutParams = LinearLayout.LayoutParams(dp(sizeDp), dp(sizeDp))
        }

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
        window.statusBarColor = BG
        window.navigationBarColor = BG
    }

    /**
     * Bottom navigation-bar inset (gesture pill or 3-button bar).
     * The app is edge-to-edge at its target SDK, so content draws
     * behind that area unless it lifts by this much. The R+ call is
     * scoped to navigationBars() so the IME never resizes anything.
     */
    fun navigationBarInsetBottom(insets: WindowInsets): Int =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            insets.getInsets(WindowInsets.Type.navigationBars()).bottom
        } else {
            @Suppress("DEPRECATION") insets.systemWindowInsetBottom
        }

    /** Top status-bar inset — the mirror of [navigationBarInsetBottom]:
     *  edge-to-edge content also draws behind the clock unless it
     *  lifts by this much. */
    fun statusBarInsetTop(insets: WindowInsets): Int =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            insets.getInsets(WindowInsets.Type.statusBars()).top
        } else {
            @Suppress("DEPRECATION") insets.systemWindowInsetTop
        }

    /**
     * Palette tints for the framework Switch (its system default is
     * teal, off-palette): terracotta family when on, DIM when off.
     */
    fun Switch.tintPalette() {
        thumbTintList = ColorStateList(
            arrayOf(intArrayOf(android.R.attr.state_checked), intArrayOf()),
            intArrayOf(PRIMARY, DIM)
        )
        trackTintList = ColorStateList(
            arrayOf(intArrayOf(android.R.attr.state_checked), intArrayOf()),
            intArrayOf(wash(PRIMARY, 130), wash(DIM, 80))
        )
    }

    fun Activity.rootColumn(): Pair<ScrollView, LinearLayout> {
        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(20), dp(20), dp(24))
        }
        val scroll = ScrollView(this).apply {
            setBackgroundColor(BG)
            addView(col)
        }
        // v0.4.6: edge-to-edge means the flat 20dp top padding left
        // the first card crowding the status bar (the question
        // screen's photo card touched the clock). Lift the column
        // by the status-bar inset, the same way the tab bar lifts
        // clear of the navigation bar — everything sits lower and
        // the screen balances.
        scroll.setOnApplyWindowInsetsListener { _, insets ->
            col.setPadding(dp(20), dp(20) + statusBarInsetTop(insets), dp(20), dp(24))
            insets
        }
        return scroll to col
    }

    fun Activity.card(): LinearLayout = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        background = rounded(20, CARD)
        setPadding(dp(16), dp(16), dp(16), dp(16))
        layoutParams = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply { setMargins(0, dp(8), 0, dp(8)) }
    }

    fun Activity.title(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 24f
        typeface = Fonts.bold(context)
        setTextColor(TEXT)
        setPadding(0, 0, 0, dp(6))
    }

    fun Activity.subtitle(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 14f
        typeface = Fonts.regular(context)
        setTextColor(DIM)
        setPadding(0, 0, 0, dp(10))
    }

    fun Activity.sectionTitle(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 17f
        typeface = Fonts.semiBold(context)
        setTextColor(TEXT)
        setPadding(0, dp(16), 0, dp(6))
    }

    /** Card/row heading (16sp SemiBold) — for titles inside a card. */
    fun Activity.cardTitle(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 16f
        typeface = Fonts.semiBold(context)
        setTextColor(TEXT)
        setPadding(0, 0, 0, dp(4))
    }

    fun Activity.label(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 12.5f
        typeface = Fonts.semiBold(context)
        letterSpacing = 0.06f
        setTextColor(DIM)
        setPadding(dp(2), dp(12), 0, dp(5))
    }

    fun Activity.text(text: String, size: Float = 16f, color: Int = TEXT): TextView = TextView(this).apply {
        this.text = text
        textSize = size
        typeface = Fonts.regular(context)
        setTextColor(color)
        setLineSpacing(0f, 1.12f)
        setPadding(0, dp(4), 0, dp(4))
    }

    /** SemiBold body text (row titles, times, card headings at body size). */
    fun Activity.semiText(text: String, size: Float = 16f, color: Int = TEXT): TextView = TextView(this).apply {
        this.text = text
        textSize = size
        typeface = Fonts.semiBold(context)
        setTextColor(color)
        setLineSpacing(0f, 1.12f)
        setPadding(0, dp(4), 0, dp(4))
    }

    private fun Button.applyIcon(act: Activity, iconRes: Int?, tint: Int) {
        if (iconRes == null) return
        val d = act.tintedDrawable(iconRes, tint, 20) ?: return
        setCompoundDrawables(d, null, null, null)
        compoundDrawablePadding = act.dp(8)
    }

    fun Activity.bigButton(
        text: String, danger: Boolean = false, iconRes: Int? = null, onClick: () -> Unit
    ): Button =
        Button(this).apply {
            this.text = text
            isAllCaps = false
            textSize = 16f
            typeface = Fonts.semiBold(context)
            val fg = if (danger) ERROR else TEXT
            setTextColor(fg)
            minHeight = dp(60)
            background = ripple(rounded(20, CARD))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { setMargins(0, dp(6), 0, dp(6)) }
            applyIcon(this@bigButton, iconRes, fg)
            setOnClickListener { onClick() }
        }

    /** The mockup's un-selected choice/tile style: card fill, stroke, quiet. */
    fun Activity.secondaryButton(
        text: String, danger: Boolean = false, iconRes: Int? = null, onClick: () -> Unit
    ): Button =
        Button(this).apply {
            this.text = text
            isAllCaps = false
            textSize = 16.5f
            typeface = Fonts.semiBold(context)
            val fg = if (danger) ERROR else TEXT
            setTextColor(fg)
            minHeight = dp(60)
            background = ripple(rounded(20, CARD))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { setMargins(0, dp(6), 0, dp(6)) }
            applyIcon(this@secondaryButton, iconRes, fg)
            setOnClickListener { onClick() }
        }

    fun Activity.primaryButton(
        text: String, iconRes: Int? = null, onClick: () -> Unit
    ): Button = Button(this).apply {
        this.text = text
        isAllCaps = false
        textSize = 16.5f
        typeface = Fonts.semiBold(context)
        setTextColor(Color.WHITE)
        minHeight = dp(60)
        val grad = GradientDrawable(
            GradientDrawable.Orientation.LEFT_RIGHT, intArrayOf(PRIMARY_DEEP, PRIMARY)
        ).apply { cornerRadius = dp(20).toFloat() }
        background = ripple(grad)
        layoutParams = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply { setMargins(0, dp(8), 0, dp(6)) }
        applyIcon(this@primaryButton, iconRes, Color.WHITE)
        setOnClickListener { onClick() }
    }

    /** Tinted banner (update notices, hints): rounded, soft colour wash. */
    fun Activity.banner(text: String, fg: Int = AMBER): TextView = TextView(this).apply {
        this.text = text
        textSize = 14.5f
        typeface = Fonts.semiBold(context)
        setTextColor(fg)
        setPadding(dp(14), dp(11), dp(14), dp(11))
        background = rounded(14, wash(fg, 36), wash(fg, 90))
        layoutParams = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply { setMargins(0, dp(7), 0, dp(7)) }
    }

    /** Small pill chip (state labels, counts): wash fill + coloured text. */
    fun Activity.chip(text: String, color: Int): TextView = TextView(this).apply {
        this.text = text
        textSize = 12f
        typeface = Fonts.semiBold(context)
        setTextColor(color)
        setPadding(dp(10), dp(4), dp(10), dp(4))
        background = rounded(100, wash(color, 36), wash(color, 90))
        layoutParams = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT
        )
    }

    /** Dot + label pill (the Home connection pill). Wash follows the dot. */
    fun Activity.pill(dotColor: Int, labelText: String): LinearLayout {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = rounded(100, wash(dotColor, 36), wash(dotColor, 90))
            setPadding(dp(10), dp(5), dp(12), dp(5))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        }
        row.addView(row.statusDot(dotColor))
        row.addView(TextView(this).apply {
            text = labelText
            textSize = 12.5f
            typeface = Fonts.semiBold(context)
            setTextColor(TEXT)
        })
        return row
    }

    /**
     * Navigation row: tinted Lucide icon chip + title + subtitle + chevron.
     * The row's `tag` is its subtitle TextView, so callers whose subtitle
     * is live data (Home's queue/teach rows) can keep updating it.
     */
    fun Activity.navItem(
        iconRes: Int, chip: Int, titleText: String, subText: String, onClick: () -> Unit
    ): LinearLayout {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = ripple(rounded(16, CARD))
            setPadding(dp(12), dp(12), dp(12), dp(12))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { setMargins(0, dp(5), 0, dp(5)) }
            isClickable = true
            setOnClickListener { onClick() }
        }
        val chipView = LinearLayout(this).apply {
            gravity = Gravity.CENTER
            background = rounded(12, wash(chip, 38), null)
            layoutParams = LinearLayout.LayoutParams(dp(42), dp(42))
        }
        chipView.addView(iconView(iconRes, chip, 22))
        row.addView(chipView)
        val texts = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(12), 0, dp(6), 0)
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        }
        texts.addView(TextView(this).apply {
            text = titleText; textSize = 16f
            typeface = Fonts.semiBold(context); setTextColor(TEXT)
        })
        val subView = TextView(this).apply {
            text = subText; textSize = 12.5f
            typeface = Fonts.regular(context); setTextColor(DIM)
        }
        texts.addView(subView)
        row.addView(texts)
        row.addView(iconView(iconRes("ic_chevron"), FAINT, 20))
        row.tag = subView
        return row
    }

    /** Stat tile: optional icon, big value, caption (Home progress cards). */
    fun Activity.stat(
        value: String, caption: String, iconRes: Int? = null, iconColor: Int = AMBER
    ): LinearLayout {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = rounded(14, BG2)
            setPadding(dp(12), dp(10), dp(12), dp(10))
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
                .apply { setMargins(dp(4), dp(4), dp(4), dp(4)) }
        }
        if (iconRes != null) box.addView(iconView(iconRes, iconColor, 20))
        box.addView(TextView(this).apply {
            text = value; textSize = 22f
            typeface = Fonts.bold(context); setTextColor(TEXT)
        })
        box.addView(TextView(this).apply {
            text = caption; textSize = 11.5f
            typeface = Fonts.regular(context); setTextColor(DIM)
        })
        return box
    }

    fun Activity.input(hint: String, value: String = "", password: Boolean = false): EditText = EditText(this).apply {
        this.hint = hint
        setText(value)
        textSize = 16f
        typeface = Fonts.regular(context)
        minHeight = dp(54)
        setTextColor(TEXT)
        setHintTextColor(FAINT)
        background = rounded(16, BG2)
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
        background = rounded(16, CARD)
        setPadding(dp(10), 0, dp(6), 0)
        layoutParams = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, dp(54)
        ).apply { setMargins(0, dp(2), 0, dp(2)) }
    }

    /** Round-rect outline provider for clipToOutline photo headers/heroes. */
    fun Activity.roundOutline(radiusDp: Int): android.view.ViewOutlineProvider =
        object : android.view.ViewOutlineProvider() {
            override fun getOutline(view: View, outline: android.graphics.Outline) {
                outline.setRoundRect(0, 0, view.width, view.height, dp(radiusDp).toFloat())
            }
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

    // -- Bottom tab bar (REDESIGN-DESIGN.md §B.5) -----------------------

    enum class Tab { HOME, LESSONS, TEACH, SETTINGS, PROGRESS }

    /** [root] goes to setContentView; content goes in [column];
     *  [updateBadges] refreshes the Lessons/Teach counts in place. */
    class TabRoot(
        val root: View,
        val column: LinearLayout,
        val updateBadges: (teach: Int, lessons: Int) -> Unit
    )

    fun Activity.tabRoot(selected: Tab, teachBadge: Int = 0, lessonBadge: Int = 0): TabRoot {
        val act = this
        val rootCol = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(BG)
            layoutParams = ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
        }
        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(20), dp(20), dp(24))
        }
        val scroll = ScrollView(this).apply {
            setBackgroundColor(BG)
            addView(col)
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f)
        }
        rootCol.addView(scroll)
        rootCol.addView(View(this).apply {
            setBackgroundColor(STROKE)
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(1))
        })
        // Balanced horizontal padding: the four weight-1 cells divide
        // the PADDED width, so the tab group sits inside the screen
        // edges instead of running to them. The BG2 background still
        // fills the full width behind the padding.
        val barSidePad = dp(12)
        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setBackgroundColor(BG2)
            setPadding(barSidePad, 0, barSidePad, 0)
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(68))
        }
        rootCol.addView(bar)
        // Edge-to-edge: without this the bar sits IN the navigation /
        // gesture area and its labels are half-clipped by the screen's
        // bottom edge. Grow the bar by the nav-bar inset and pad the
        // bar's content up by the same amount — the BG2 fill still
        // reaches the screen edge, the 68dp content band is unchanged,
        // and the ScrollView above (in-flow, weight 1) simply gets
        // shorter: content can never hide behind the raised bar.
        val barBaseHeight = dp(68)
        rootCol.setOnApplyWindowInsetsListener { _, insets ->
            val bottom = navigationBarInsetBottom(insets)
            // Preserve the horizontal padding set at construction —
            // a bare setPadding(0,0,0,bottom) here would silently
            // widen the tab group back to the screen edges.
            bar.setPadding(barSidePad, 0, barSidePad, bottom)
            bar.layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, barBaseHeight + bottom)
            insets
        }

        data class TabSpec(
            val tab: Tab, val icon: String, val label: String,
            val dest: Class<out Activity>
        )
        val specs = listOf(
            TabSpec(Tab.HOME, "ic_home", "Home", MainActivity::class.java),
            TabSpec(Tab.LESSONS, "ic_lessons", "Lessons", QueueActivity::class.java),
            TabSpec(Tab.TEACH, "ic_teach", "Teach", TeachListActivity::class.java),
            TabSpec(Tab.SETTINGS, "ic_settings", "Settings", SettingsActivity::class.java)
        )
        val badges = mutableMapOf<Tab, TextView>()
        for (spec in specs) {
            val active = spec.tab == selected
            val cell = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                gravity = Gravity.CENTER
                layoutParams = LinearLayout.LayoutParams(
                    0, ViewGroup.LayoutParams.MATCH_PARENT, 1f)
                isClickable = true
                if (!active) {
                    // Plain intents, no flags, no finish(): the Back
                    // stack unwinds exactly as the old nav rows did.
                    setOnClickListener {
                        act.startActivity(Intent(act, spec.dest))
                    }
                }
            }
            val wrap = FrameLayout(this).apply {
                // Explicitly centred in the cell (not just via the
                // cell's inherited gravity): the pill + icon share
                // this wrap's centre, and the label below is centred
                // on the same slice centre.
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.WRAP_CONTENT,
                    ViewGroup.LayoutParams.WRAP_CONTENT
                ).apply { gravity = Gravity.CENTER_HORIZONTAL }
            }
            val iconHolder = LinearLayout(this).apply {
                gravity = Gravity.CENTER
                if (active) background = rounded(14, CARD, null)
                setPadding(dp(12), dp(3), dp(12), dp(3))
            }
            iconHolder.addView(
                iconView(iconRes(spec.icon), if (active) AMBER_LIGHT else DIM, 23))
            wrap.addView(iconHolder)
            val badge = TextView(this).apply {
                textSize = 10f
                typeface = Fonts.bold(context)
                setTextColor(BG)
                gravity = Gravity.CENTER
                background = GradientDrawable().apply {
                    shape = GradientDrawable.OVAL
                    setColor(AMBER)
                }
                visibility = View.GONE
                layoutParams = FrameLayout.LayoutParams(
                    dp(16), dp(16), Gravity.END or Gravity.TOP)
            }
            wrap.addView(badge)
            badges[spec.tab] = badge
            cell.addView(wrap)
            cell.addView(TextView(this).apply {
                text = spec.label
                textSize = 11f
                typeface = if (active) Fonts.semiBold(context) else Fonts.regular(context)
                setTextColor(if (active) TEXT else DIM)
                // Centred BY CONSTRUCTION: the label spans the full
                // slice width and centres its text inside it, so the
                // word sits on the slice centre (directly under the
                // icon) whatever its length. The old bare TextView
                // (wrap-content, no gravity of its own) relied on the
                // cell's inherited gravity + the TextView's internal
                // layout, and on Kris's phone the label row landed on
                // a wider, left-shifted geometry than the icon row —
                // worst at the edges ("Home" clipped at the left).
                gravity = Gravity.CENTER
                textAlignment = View.TEXT_ALIGNMENT_CENTER
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.WRAP_CONTENT)
            })
            bar.addView(cell)
        }
        fun setBadge(tab: Tab, count: Int) {
            val b = badges[tab] ?: return
            if (count > 0) {
                b.text = if (count > 99) "99+" else count.toString()
                b.visibility = View.VISIBLE
            } else {
                b.visibility = View.GONE
            }
        }
        val update = { teach: Int, lessons: Int ->
            setBadge(Tab.TEACH, teach)
            setBadge(Tab.LESSONS, lessons)
        }
        update(teachBadge, lessonBadge)
        return TabRoot(rootCol, col, update)
    }
}
