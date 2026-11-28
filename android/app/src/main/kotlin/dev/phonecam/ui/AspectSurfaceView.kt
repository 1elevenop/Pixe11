package dev.phonecam.ui

import android.content.Context
import android.util.AttributeSet
import android.view.SurfaceView

/** SurfaceView that measures itself to the largest [setAspect] rectangle fitting its bounds. */
class AspectSurfaceView(ctx: Context, attrs: AttributeSet? = null) : SurfaceView(ctx, attrs) {
    private var aspectW = 16
    private var aspectH = 9

    fun setAspect(w: Int, h: Int) {
        if (w <= 0 || h <= 0 || (w == aspectW && h == aspectH)) return
        aspectW = w
        aspectH = h
        requestLayout()
    }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        val maxW = MeasureSpec.getSize(widthMeasureSpec)
        val maxH = MeasureSpec.getSize(heightMeasureSpec)
        var w = maxW
        var h = (maxW.toLong() * aspectH / aspectW).toInt()
        if (h > maxH) {
            h = maxH
            w = (maxH.toLong() * aspectW / aspectH).toInt()
        }
        setMeasuredDimension(w, h)
    }
}
