package mx.abarpay.mobile

import android.content.Context
import android.util.AtomicFile
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import mx.abarpay.mobile.persistence.AndroidKeystoreKeyProvider
import mx.abarpay.mobile.persistence.Ciphertext
import mx.abarpay.mobile.persistence.CryptoBox
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.math.BigDecimal
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.TimeUnit

internal data class LinkedProduct(
    val id: String,
    val name: String,
    val unit: String,
    val category: String,
    val stock: Int,
    val minimum: Int,
    val revision: Long,
    val tracked: Boolean,
    val review: Boolean,
    val price: Long,
    val updatedAt: Double,
    val cases: List<JSONObject>,
    val aliases: List<String>,
) {
    companion object {
        fun from(value: JSONObject) = LinkedProduct(
            value.getString("id"), value.getString("name"), value.getString("unit"),
            value.optString("category").takeUnless { it == "null" }.orEmpty(),
            value.getInt("stockMilli"), value.getInt("minimumMilli"), value.getLong("stockRevision"),
            value.getBoolean("tracked"), value.optBoolean("needsReview"), value.getLong("priceCents"),
            value.optDouble("updatedAt", 0.0), value.optJSONArray("cases")?.objects().orEmpty(),
            value.optJSONArray("aliases")?.let { raw -> List(raw.length()) { raw.getString(it) } }.orEmpty(),
        )
    }

    fun json() = JSONObject()
        .put("id", id).put("name", name).put("unit", unit).put("category", category)
        .put("stockMilli", stock).put("minimumMilli", minimum).put("stockRevision", revision)
        .put("tracked", tracked).put("needsReview", review).put("priceCents", price)
        .put("updatedAt", updatedAt).put("cases", JSONArray(cases)).put("aliases", JSONArray(aliases))
}

internal enum class InventoryLineState { DRAFT, UNCONFIRMED, SAVED, CONFLICT, REJECTED }

internal data class InventoryLine(
    val product: LinkedProduct,
    val quantity: String = "",
    val kind: String = "count",
    val reason: String = "",
    val key: String = UUID.randomUUID().toString(),
    val state: InventoryLineState = InventoryLineState.DRAFT,
    val outcome: JSONObject? = null,
) {
    val milli get() = inventoryQuantity(quantity, product.unit)
    val ready get() = state == InventoryLineState.DRAFT && milli != null &&
        (kind == "count" || (milli != 0 && reason.isNotBlank()))

    fun payload() = JSONObject().put("kind", kind).put("quantityMilli", checkNotNull(milli))
        .put("reason", reason.trim()).put("unit", product.unit)
        .put("expectedRevision", if (kind == "count") product.revision else JSONObject.NULL)

    fun json() = JSONObject().put("product", product.json()).put("quantity", quantity)
        .put("kind", kind).put("reason", reason).put("key", key).put("state", state.name)
        .put("outcome", outcome)

    companion object {
        fun from(value: JSONObject) = InventoryLine(
            LinkedProduct.from(value.getJSONObject("product")), value.getString("quantity"),
            value.getString("kind"), value.getString("reason"), value.getString("key"),
            InventoryLineState.valueOf(value.getString("state")), value.optJSONObject("outcome"),
        )
    }
}

internal fun inventoryQuantity(text: String, unit: String): Int? {
    val canonical = text.trim().replace(',', '.')
    if (!Regex("[0-9]{1,7}(\\.[0-9]{1,3})?").matches(canonical)) return null
    val value = BigDecimal(canonical).movePointRight(3).toLong()
    if (value > Int.MAX_VALUE) return null
    return value.toInt().takeIf { it % 1000 == 0 || unit in setOf("kg", "g", "litro") }
}

internal class InventoryRequestFailure(val status: Int, val outcome: JSONObject) : Exception(
    outcome.optString("message").ifBlank { "No se pudo completar la operación." },
)

internal class LinkedInventoryApi(
    baseUrl: String,
    tenantId: String,
    private val auth: OwnerAuth,
    private val actorId: String,
) {
    private val base = baseUrl.trimEnd('/') + "/api/mobile/" + UUID.fromString(tenantId) + "/inventory/v2"
    private val client = OkHttpClient.Builder().callTimeout(12, TimeUnit.SECONDS)
        .followRedirects(false).followSslRedirects(false).build()

    suspend fun request(
        path: String = "",
        query: Map<String, String> = emptyMap(),
        body: JSONObject? = null,
        key: String? = null,
    ): JSONObject = withContext(Dispatchers.IO) {
        val token = auth.accessToken() ?: throw InventoryRequestFailure(401, JSONObject().put("message", "Vuelve a entrar con tu celular."))
        val url = (base + path).toHttpUrl().newBuilder()
        query.forEach { (name, value) -> url.addQueryParameter(name, value) }
        val builder = Request.Builder().url(url.build()).header("Authorization", "Bearer $token")
            .header("X-Inventory-Actor", actorId)
        if (key != null) builder.header("Idempotency-Key", key)
        if (body != null) builder.post(body.toString().toRequestBody("application/json".toMediaType()))
        client.newCall(builder.build()).execute().use { response ->
            val result = runCatching { JSONObject(response.body?.string().orEmpty()) }.getOrDefault(JSONObject())
            if (!response.isSuccessful) {
                val inner = result.optJSONObject("detail") ?: result
                if (result.opt("detail") is String) inner.put("message", result.getString("detail"))
                throw InventoryRequestFailure(response.code, inner)
            }
            result
        }
    }
}

internal class InventoryJournal(context: Context, base: String, tenant: String, actor: String) {
    private val scope = "${base.trimEnd('/')}:$tenant:$actor"
    private val digest = MessageDigest.getInstance("SHA-256").digest(scope.encodeToByteArray())
        .joinToString("") { "%02x".format(it.toInt() and 255) }
    private val root = File(context.noBackupFilesDir, "inventory")
    private val crypto by lazy { CryptoBox(AndroidKeystoreKeyProvider().getOrCreate()) }
    private fun file(kind: String) = AtomicFile(File(root, "$digest.$kind"))

    fun read(kind: String): JSONObject? {
        val file = file(kind)
        val stored = try {
            file.readFully()
        } catch (_: java.io.FileNotFoundException) {
            return null
        }
        val encrypted = Ciphertext.decode(stored.decodeToString())
        return JSONObject(crypto.decrypt(encrypted).decodeToString()).also {
            check(it.getString("scope") == "$scope:$kind")
        }.getJSONObject("data")
    }

    fun write(kind: String, data: JSONObject) {
        check(root.isDirectory || root.mkdirs())
        val scoped = JSONObject().put("scope", "$scope:$kind").put("data", data)
        val bytes = crypto.encrypt(scoped.toString().encodeToByteArray()).encode().encodeToByteArray()
        val file = file(kind)
        val stream = file.startWrite()
        try {
            stream.write(bytes)
            file.finishWrite(stream)
        } catch (failure: Exception) {
            file.failWrite(stream)
            throw failure
        }
    }
}
