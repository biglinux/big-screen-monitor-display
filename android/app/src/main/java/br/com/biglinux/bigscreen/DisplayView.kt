package br.com.biglinux.bigscreen

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Rect
import android.os.Build
import android.os.Bundle
import android.os.SystemClock
import android.view.MotionEvent
import android.view.View
import android.view.WindowInsets
import android.view.accessibility.AccessibilityNodeInfo

/**
 * Shows the computer's frame scaled to fit (aspect kept, centred, filtered)
 * and turns touches into frame coordinates. One finger only: the theme's
 * touch interface on the computer recognises taps, holds and swipes.
 * Two fingers open the app's own menu instead (nothing is sent).
 */
class DisplayView(context: Context) : View(context) {
    interface Listener {
        fun onTouch(kind: Int, x: Int, y: Int)

        /** Size of the area for the picture: [safeWidth] and [safeHeight]. */
        fun onViewSize(w: Int, h: Int)
        fun onAppMenu()
        fun onAnyTouch()
    }

    var listener: Listener? = null
    var canvas = FrameCanvas()          // the activity hands its own in
    var touchEnabled = true
    var shiftX = 0
    var shiftY = 0

    /** Full screen: the picture may use the area of the system bars, which are hidden. */
    var belowBars = true
        set(value) {
            if (field == value) return
            field = value
            requestApplyInsets()
        }
    private val unsafe = Rect()         // width of the camera cutout and visible bars at each side
    val safeWidth get() = width - unsafe.left - unsafe.right
    val safeHeight get() = height - unsafe.top - unsafe.bottom
    private val dest = Rect()
    private val paint = Paint(Paint.FILTER_BITMAP_FLAG or Paint.ANTI_ALIAS_FLAG)
    private var tracking = false
    private var lastMove = 0L
    private var multi = false

    init {
        setBackgroundColor(Color.BLACK)
        isFocusable = true
        contentDescription = context.getString(R.string.display_description)
    }

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        super.onSizeChanged(w, h, oldw, oldh)
        listener?.onViewSize(safeWidth, safeHeight)
    }

    @Suppress("DEPRECATION")
    override fun onApplyWindowInsets(insets: WindowInsets): WindowInsets {
        val sides = Rect()
        if (!belowBars) {
            sides.set(insets.systemWindowInsetLeft, insets.systemWindowInsetTop, insets.systemWindowInsetRight,
                insets.systemWindowInsetBottom)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            insets.displayCutout?.let {
                sides.set(maxOf(sides.left, it.safeInsetLeft), maxOf(sides.top, it.safeInsetTop),
                    maxOf(sides.right, it.safeInsetRight), maxOf(sides.bottom, it.safeInsetBottom))
            }
        }
        if (sides != unsafe) {
            unsafe.set(sides)
            listener?.onViewSize(safeWidth, safeHeight)
            invalidate()
        }
        return insets
    }

    /** The app menu for screen readers, whose gestures never reach [onTouchEvent]. */
    override fun onInitializeAccessibilityNodeInfo(info: AccessibilityNodeInfo) {
        super.onInitializeAccessibilityNodeInfo(info)
        info.addAction(AccessibilityNodeInfo.AccessibilityAction(R.id.action_app_menu,
            context.getString(R.string.menu_settings_button)))
    }

    override fun performAccessibilityAction(action: Int, arguments: Bundle?): Boolean {
        if (action != R.id.action_app_menu) return super.performAccessibilityAction(action, arguments)
        listener?.onAppMenu()
        return true
    }

    private fun layoutDest(): Boolean {
        val cw = canvas.width
        val ch = canvas.height
        if (cw <= 0 || ch <= 0 || safeWidth <= 0 || safeHeight <= 0) return false
        val scale = minOf(safeWidth.toFloat() / cw, safeHeight.toFloat() / ch)
        val w = (cw * scale).toInt()
        val h = (ch * scale).toInt()
        val left = unsafe.left + (safeWidth - w) / 2 + shiftX
        val top = unsafe.top + (safeHeight - h) / 2 + shiftY
        dest.set(left, top, left + w, top + h)
        return true
    }

    override fun onDraw(c: Canvas) {
        super.onDraw(c)
        if (layoutDest()) canvas.draw(c, dest, paint)
    }

    @SuppressLint("ClickableViewAccessibility")
    override fun onTouchEvent(event: MotionEvent): Boolean {
        listener?.onAnyTouch()
        when (event.actionMasked) {
            MotionEvent.ACTION_POINTER_DOWN -> {
                if (tracking) send(Bsdp.TOUCH_CANCEL, event)
                tracking = false
                multi = true
                return true
            }
            MotionEvent.ACTION_DOWN -> {
                multi = false
                if (!touchEnabled || !layoutDest()) return true
                tracking = true
                send(Bsdp.TOUCH_DOWN, event)
            }
            MotionEvent.ACTION_MOVE -> if (tracking) {
                val now = SystemClock.uptimeMillis()
                if (now - lastMove >= 16) {
                    lastMove = now
                    send(Bsdp.TOUCH_MOVE, event)
                }
            }
            MotionEvent.ACTION_UP -> {
                if (tracking) send(Bsdp.TOUCH_UP, event)
                tracking = false
                if (multi) listener?.onAppMenu()
                multi = false
            }
            MotionEvent.ACTION_CANCEL -> {
                if (tracking) send(Bsdp.TOUCH_CANCEL, event)
                tracking = false
                multi = false
            }
        }
        return true
    }

    private fun send(kind: Int, event: MotionEvent) {
        val w = canvas.width                 // 0 as soon as the session ended, in its own thread
        val h = canvas.height
        if (w <= 0 || h <= 0 || dest.width() <= 0 || dest.height() <= 0) return
        val x = ((event.getX(0) - dest.left) * w / dest.width()).toInt().coerceIn(0, w - 1)
        val y = ((event.getY(0) - dest.top) * h / dest.height()).toInt().coerceIn(0, h - 1)
        listener?.onTouch(kind, x, y)
    }
}
