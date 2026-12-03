package mx.abarpay.mobile

import android.net.Uri
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.util.concurrent.TimeUnit

internal data class EmployeeAccess(
    val tenantId: String,
    val name: String,
    val canSell: Boolean,
    val canFiado: Boolean,
    val canInventory: Boolean,
    val syncOnly: Boolean = false,
)

internal data class EmployeeTask(val id: String, val title: String, val dueDate: String?, val status: String) {
    constructor(row: JSONObject) : this(
        row.getString("id"),
        row.getString("title"),
        row.optString("dueDate").takeUnless { row.isNull("dueDate") },
        row.optString("status", "open"),
    )
}

internal class EmployeeApi(baseUrl: String, private val auth: OwnerAuth) {
    private val base = baseUrl.trimEnd('/')
    private val client = OkHttpClient.Builder().callTimeout(10, TimeUnit.SECONDS)
        .followRedirects(false).followSslRedirects(false).build()

    suspend fun invitation(token: String): JSONObject =
        if (token.startsWith("private_")) request(
            "/api/employee-enrollment/preview", JSONObject().put("enrollmentCode", token), authenticated = false,
        ) else request(invitePath(token), authenticated = false)

    suspend fun accept(token: String, name: String): JSONObject =
        request(invitePath(token) + "/accept", JSONObject().put("name", name))

    suspend fun tasks(tenantId: String): List<EmployeeTask> =
        request("/api/employee/$tenantId/tasks?include_completed=true").getJSONArray("items").objects().map(::EmployeeTask)

    suspend fun completeTask(tenantId: String, taskId: String): EmployeeTask =
        EmployeeTask(request("/api/employee/$tenantId/tasks/$taskId/complete", JSONObject()))

    suspend fun memberships(): List<EmployeeAccess> = request("/api/me/memberships?include_inactive=true").also { response ->
        response.optString("actorId").takeIf { it.isNotBlank() }?.let { auth.rememberInventoryActor(base, it) }
    }.getJSONArray("items").objects()
        .filter { it.optString("role") == "employee" && it.optBoolean("active") }
        .map {
            EmployeeAccess(
                tenantId = it.getString("tenantId"),
                name = it.optString("storeName").ifBlank { it.optString("tenantName") },
                canSell = it.optBoolean("canSell"),
                canFiado = it.optBoolean("canFiado"),
                canInventory = it.optBoolean("canInventory"),
                syncOnly = it.optBoolean("syncOnly"),
            )
        }

    suspend fun request(
        path: String,
        body: JSONObject? = null,
        key: String? = null,
        authenticated: Boolean = true,
    ): JSONObject {
        val token = if (authenticated) {
            auth.accessToken() ?: throw ApiFailure(401, "Vuelve a entrar con tu celular.")
        } else null
        return withContext(Dispatchers.IO) {
            val builder = Request.Builder().url(base + path)
            if (token != null) builder.header("Authorization", "Bearer " + token)
            if (key != null) builder.header("Idempotency-Key", key)
            if (body != null) builder.post(body.toString().toRequestBody("application/json".toMediaType()))
            client.newCall(builder.build()).execute().use { response ->
                val raw = response.body?.string().orEmpty()
                val data = runCatching { JSONObject(raw) }.getOrNull()
                if (!response.isSuccessful) {
                    val detail = data?.opt("detail") as? String
                    throw ApiFailure(response.code, detail ?: "No se pudo completar. Intenta de nuevo.")
                }
                checkNotNull(data)
            }
        }
    }

    private fun invitePath(token: String) = "/api/tenant/members/invites/" + Uri.encode(token)
}
