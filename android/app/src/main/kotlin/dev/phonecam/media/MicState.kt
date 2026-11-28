package dev.phonecam.media

/**
 * Service-level mic on/off that outlives the capture object: a `mic` command that arrives before the
 * capture exists is remembered and applied on [attach]. Each client session starts with [newSession] (on).
 */
class MicState {
    @Volatile var on = true
        private set
    @Volatile private var target: ((Boolean) -> Unit)? = null

    fun newSession() { on = true }

    fun set(value: Boolean) {
        on = value
        target?.invoke(value)
    }

    /** Applies the current state to [apply] now and forwards later changes. */
    fun attach(apply: (Boolean) -> Unit) {
        target = apply
        apply(on)
    }

    fun detach() { target = null }
}
