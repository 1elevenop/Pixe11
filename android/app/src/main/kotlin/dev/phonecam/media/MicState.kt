package dev.phonecam.media

/**
 * Service-level mic on/off that outlives the capture object: a `mic` command that arrives before the
 * capture exists is remembered and applied on [attach]. Each client session starts with [newSession] (on),
 * which the caller must invoke on the thread that also delivers `mic` commands, ahead of them.
 *
 * All operations are mutually exclusive and apply under the lock, so the target always ends up with the
 * latest value, in order.
 */
class MicState {
    private val lock = Any()
    @Volatile var on = true
        private set
    private var target: ((Boolean) -> Unit)? = null

    fun newSession() = synchronized(lock) { on = true }

    fun set(value: Boolean) = synchronized(lock) {
        on = value
        target?.invoke(value)
    }

    /** Applies the current state to [apply] now and forwards later changes. */
    fun attach(apply: (Boolean) -> Unit) = synchronized(lock) {
        target = apply
        apply(on)
    }

    fun detach() = synchronized(lock) { target = null }
}
