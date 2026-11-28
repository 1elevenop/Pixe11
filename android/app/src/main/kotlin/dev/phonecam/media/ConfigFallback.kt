package dev.phonecam.media

/**
 * Decides which stream config to run after one fails at runtime (encoder rejects it, the camera
 * session fails to configure, fatal codec error). Not thread-safe; the service uses it from its
 * control thread. Nothing is persisted: "last good" lives in memory only.
 *
 * Within one failure episode each candidate is tried at most once, in the order [lastGood] then
 * [defaults]; when both are used up [failed] returns null and the caller stays stopped instead of
 * looping. An episode ends when a config is confirmed running ([succeeded]) or a fresh attempt
 * begins ([newEpisode], e.g. a PC client authenticates again).
 */
class ConfigFallback(private val defaults: StreamConfig = StreamConfig()) {
    /** The last config confirmed to produce video, or null. */
    var lastGood: StreamConfig? = null
        private set

    private val tried = HashSet<StreamConfig>()

    /** [cfg] produced video: remember it and end the failure episode. */
    fun succeeded(cfg: StreamConfig) {
        lastGood = cfg
        tried.clear()
    }

    /** Forget which configs failed, so the next failure may revert again. */
    fun newEpisode() {
        tried.clear()
    }

    /** [cfg] failed: the config to try next, or null to stay stopped. */
    fun failed(cfg: StreamConfig): StreamConfig? {
        tried += cfg
        return listOfNotNull(lastGood, defaults).firstOrNull { it !in tried }
    }
}
