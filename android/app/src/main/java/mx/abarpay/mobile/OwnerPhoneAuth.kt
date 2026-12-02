package mx.abarpay.mobile

import android.content.Context
import android.os.SystemClock
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.TimeUnit

interface OwnerAuth {
    fun inventoryActor(baseUrl: String): String? = null
    fun rememberInventoryActor(baseUrl: String, actor: String) {}
    suspend fun privateEnrollmentAvailable(): Boolean = false
    suspend fun redeemPrivateEnrollment(code: String, employee: Boolean = false) { error("Private enrollment unavailable") }
    suspend fun accessToken(): String?
    suspend fun startEnrollment(phone: String, inviteToken: String? = null): String
    suspend fun verifyEnrollment(challengeId: String, code: String)
    fun takeEnrollmentRecoveryCode(): String? = null
    fun pendingTransfer(): String? = null
    fun pendingTransferIsAssisted(): Boolean = false
    suspend fun startTransfer(recoveryCode: String?): String = error("Transfer unavailable")
    suspend fun approveTransfer(requestId: String, tenantId: String) { error("Transfer unavailable") }
    suspend fun redeemTransfer(requestId: String) { error("Transfer unavailable") }
    fun clearPendingTransfer() {}
}

internal class OwnerPhoneAuth(context: Context, private val baseUrl: String) : OwnerAuth {
    private val app = context.applicationContext
    private val prefs = app.getSharedPreferences("abarpay_owner_device", Context.MODE_PRIVATE)
    private val client = OkHttpClient.Builder().callTimeout(10, TimeUnit.SECONDS)
        .followRedirects(false).followSslRedirects(false).build()
    private val mutex = Mutex()
    private var token: String? = null
    private var expiresAt = 0L
    private var enrollmentRecoveryCode: String? = null
    private val transferKey = "owner-transfer:${baseUrl.trimEnd('/')}"

    override fun takeEnrollmentRecoveryCode(): String? =
        enrollmentRecoveryCode.also { enrollmentRecoveryCode = null }

    override fun pendingTransfer(): String? = prefs.getString(transferKey, null)

    override fun pendingTransferIsAssisted(): Boolean = prefs.getBoolean("$transferKey:assisted", false)

    override fun clearPendingTransfer() {
        prefs.edit().remove(transferKey).remove("$transferKey:assisted").commit()
    }

    override suspend fun startTransfer(recoveryCode: String?): String = withContext(Dispatchers.IO) {
        val requestId = pendingTransfer() ?: UUID.randomUUID().toString()
        check(prefs.edit().putString(transferKey, requestId)
            .putBoolean("$transferKey:assisted", recoveryCode != null).commit())
        val device = ownerDeviceId(app)
        val key = OwnerDeviceKey.getOrCreate()
        val digest = recoveryCode?.let(::digest).orEmpty()
        val signature = OwnerQrCrypto.sign(key.private, "abarpay-owner-transfer-start:$requestId:$device:$digest")
        post("transfer/start", JSONObject().put("requestId", requestId).put("deviceId", device)
            .put("publicKey", OwnerQrCrypto.publicKeyPem(key.public)).put("signature", signature)
            .put("recoveryCode", recoveryCode))
        requestId
    }

    override suspend fun approveTransfer(requestId: String, tenantId: String) {
        val bearer = accessToken() ?: throw ApiFailure(401, "Entra con tu celular vinculado.")
        withContext(Dispatchers.IO) {
            val id = UUID.fromString(requestId).toString()
            val signature = OwnerQrCrypto.sign(OwnerDeviceKey.getOrCreate().private,
                "abarpay-owner-transfer-approve:$id:$tenantId")
            postPath("/api/auth/owner/transfer/$id/approve",
                JSONObject().put("tenantId", tenantId).put("signature", signature), bearer)
        }
    }

    override suspend fun redeemTransfer(requestId: String) = mutex.withLock {
        withContext(Dispatchers.IO) {
            val id = UUID.fromString(requestId).toString()
            val signature = OwnerQrCrypto.sign(OwnerDeviceKey.getOrCreate().private,
                "abarpay-owner-transfer-redeem:$id")
            check(prefs.edit().putBoolean("enrollment_attempted", true).commit())
            cache(post("transfer/$id/redeem", JSONObject().put("signature", signature)))
            clearPendingTransfer()
        }
    }

    override fun inventoryActor(baseUrl: String): String? =
        prefs.getString("inventory-actor:${baseUrl.trimEnd('/')}", null)

    override fun rememberInventoryActor(baseUrl: String, actor: String) {
        prefs.edit().putString("inventory-actor:${baseUrl.trimEnd('/')}", actor).commit()
    }

    override suspend fun accessToken(): String? = mutex.withLock {
        if (SystemClock.elapsedRealtime() < expiresAt) return@withLock token
        if (!prefs.getBoolean("enrollment_attempted", false)) return@withLock null
        withContext(Dispatchers.IO) {
            val deviceId = ownerDeviceId(app)
            val challenge = post("device/start", JSONObject().put("deviceId", deviceId))
                .getString("challengeId")
            val result = try {
                verify("device", challenge)
            } catch (failure: ApiFailure) {
                if (failure.code == 401) return@withContext null
                throw failure
            }
            cache(result)
        }
    }

    override suspend fun privateEnrollmentAvailable(): Boolean = withContext(Dispatchers.IO) {
        val request = Request.Builder().url(baseUrl.trimEnd('/') + "/api/auth/owner/enrollment").build()
        client.newCall(request).execute().use { response ->
            response.isSuccessful && JSONObject(checkNotNull(response.body).string()).optBoolean("private")
        }
    }

    override suspend fun redeemPrivateEnrollment(code: String, employee: Boolean) = mutex.withLock {
        withContext(Dispatchers.IO) {
            val pair = OwnerDeviceKey.getOrCreate()
            val deviceId = ownerDeviceId(app)
            val digest = digest(code)
            val role = if (employee) "employee" else "owner"
            val signature = OwnerQrCrypto.sign(pair.private, "abarpay-$role-private:$deviceId:$digest")
            check(prefs.edit().putBoolean("enrollment_attempted", true).commit())
            val body = JSONObject().put("deviceId", deviceId)
                .put("publicKey", OwnerQrCrypto.publicKeyPem(pair.public))
                .put("enrollmentCode", code).put("signature", signature).put("includeRecoveryCode", !employee)
            val path = if (employee) "/api/employee-enrollment/redeem" else "/api/auth/owner/private/redeem"
            cacheEnrollment(postPath(path, body))
            Unit
        }
    }

    override suspend fun startEnrollment(phone: String, inviteToken: String?): String = withContext(Dispatchers.IO) {
        val pair = OwnerDeviceKey.getOrCreate()
        post(
            "phone/start",
            JSONObject().put("phone", phone).put("deviceId", ownerDeviceId(app))
                .put("publicKey", OwnerQrCrypto.publicKeyPem(pair.public))
                .put("inviteToken", inviteToken),
        ).getString("challengeId")
    }

    override suspend fun verifyEnrollment(challengeId: String, code: String) {
        mutex.withLock {
            withContext(Dispatchers.IO) {
                // Persist the attempt before sending it. If the response is lost,
                // the original key can prove enrollment on the next entry.
                prefs.edit().putBoolean("enrollment_attempted", true)
                    .remove("inventory-actor:${baseUrl.trimEnd('/')}").commit()
                token = null
                expiresAt = 0
                cacheEnrollment(verify("phone", challengeId, code))
            }
        }
    }

    private fun verify(method: String, challengeId: String, code: String? = null): JSONObject {
        val operation = if (method == "phone") "enroll" else "signin"
        val key = OwnerDeviceKey.getOrCreate()
        val signature = OwnerQrCrypto.sign(key.private, "abarpay-owner-$operation:$challengeId")
        val body = JSONObject().put("challengeId", challengeId).put("signature", signature)
        if (code != null) body.put("code", code).put("includeRecoveryCode", true)
        return post("$method/verify", body)
    }

    private fun cache(result: JSONObject): String {
        val received = result.getString("accessToken")
        token = received
        expiresAt = SystemClock.elapsedRealtime() + (result.getLong("expiresIn") - 5) * 1000
        return received
    }

    private fun cacheEnrollment(result: JSONObject) {
        cache(result)
        enrollmentRecoveryCode = result.optString("recoveryCode").takeIf { it.isNotBlank() }
    }

    private fun digest(value: String): String =
        MessageDigest.getInstance("SHA-256").digest(value.toByteArray())
            .joinToString("") { "%02x".format(it.toInt() and 0xff) }

    private fun post(path: String, body: JSONObject): JSONObject = postPath("/api/auth/owner/" + path, body)

    private fun postPath(path: String, body: JSONObject, bearer: String? = null): JSONObject {
        val request = Request.Builder().url(baseUrl.trimEnd('/') + path)
            .apply { if (bearer != null) header("Authorization", "Bearer $bearer") }
            .post(body.toString().toRequestBody("application/json".toMediaType())).build()
        client.newCall(request).execute().use { response ->
            if (!response.isSuccessful) {
                val message = when (response.code) {
                    401 -> "Ese código ya no sirve o no coincide. Revísalo o pide otro."
                    403 -> "Usa el número al que te invitó la tienda. Si el enlace venció, pide otro."
                    409 -> "Este número ya está vinculado. Usa el otro celular o contacta a Abarpay."
                    422 -> "Revisa que el número y el código estén completos."
                    429 -> "Espera un momento antes de volver a intentar."
                    else -> "El servicio no respondió. Intenta de nuevo."
                }
                val detail = if (path.contains("/transfer/")) {
                    runCatching { JSONObject(response.body?.string().orEmpty()).optString("detail") }
                        .getOrNull()?.takeIf { it.isNotBlank() }
                } else null
                throw ApiFailure(response.code, detail ?: message)
            }
            return JSONObject(checkNotNull(response.body).string())
        }
    }
}
