package dev.phonecam.ui

import android.graphics.Canvas
import android.graphics.ColorFilter
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.drawable.Drawable

/** The faint dot grid behind the whole screen (the PC window's backdrop): one dot every [step] px. */
class DotGridDrawable(private val bg: Int, dot: Int, private val step: Float, private val radius: Float) : Drawable() {
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = dot }

    override fun draw(canvas: Canvas) {
        val b = bounds
        canvas.drawColor(bg)
        var y = b.top + step / 2
        while (y < b.bottom) {
            var x = b.left + step / 2
            while (x < b.right) {
                canvas.drawCircle(x, y, radius, paint)
                x += step
            }
            y += step
        }
    }

    override fun setAlpha(alpha: Int) { paint.alpha = alpha }
    override fun setColorFilter(colorFilter: ColorFilter?) { paint.colorFilter = colorFilter }
    @Deprecated("Deprecated in Java")
    override fun getOpacity() = PixelFormat.OPAQUE
}

/** Viewfinder corner brackets inset [inset] px inside the bounds, [arm] px long (the PC preview frame). */
class CornerBracketsDrawable(colour: Int, stroke: Float, private val arm: Float, private val inset: Float) : Drawable() {
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = colour
        style = Paint.Style.STROKE
        strokeWidth = stroke
        strokeCap = Paint.Cap.SQUARE
    }

    override fun draw(canvas: Canvas) {
        val l = bounds.left + inset
        val t = bounds.top + inset
        val r = bounds.right - inset
        val b = bounds.bottom - inset
        for ((x, y, dx, dy) in listOf(
            floatArrayOf(l, t, 1f, 1f), floatArrayOf(r, t, -1f, 1f),
            floatArrayOf(l, b, 1f, -1f), floatArrayOf(r, b, -1f, -1f),
        )) {
            canvas.drawLine(x, y, x + dx * arm, y, paint)
            canvas.drawLine(x, y, x, y + dy * arm, paint)
        }
    }

    override fun setAlpha(alpha: Int) { paint.alpha = alpha }
    override fun setColorFilter(colorFilter: ColorFilter?) { paint.colorFilter = colorFilter }
    @Deprecated("Deprecated in Java")
    override fun getOpacity() = PixelFormat.TRANSLUCENT
}
