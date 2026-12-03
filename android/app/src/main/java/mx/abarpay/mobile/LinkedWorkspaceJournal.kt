package mx.abarpay.mobile

import android.content.Context
import android.util.AtomicFile
import mx.abarpay.mobile.persistence.AndroidKeystoreKeyProvider
import mx.abarpay.mobile.persistence.Ciphertext
import mx.abarpay.mobile.persistence.CryptoBox
import mx.abarpay.mobile.persistence.KeyProvider
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest

internal class LinkedWorkspaceJournal(
    context: Context, base: String, tenant: String, actor: String, workspace: String,
    keyProvider: KeyProvider = AndroidKeystoreKeyProvider(),
) {
    private val scope = "${base.trimEnd('/')}:$tenant:$actor"
    private val digest = MessageDigest.getInstance("SHA-256").digest(scope.encodeToByteArray())
        .joinToString("") { "%02x".format(it.toInt() and 255) }
    private val root = File(context.noBackupFilesDir, workspace)
    private val crypto by lazy { CryptoBox(keyProvider.getOrCreate()) }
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
