package com.heterokb.mobile;

import android.content.Context;
import android.security.keystore.*;
import android.util.AtomicFile;
import java.io.*;
import java.security.KeyStore;
import javax.crypto.*;
import javax.crypto.spec.GCMParameterSpec;
import org.json.JSONObject;
import static java.nio.charset.StandardCharsets.UTF_8;

final class Vault {
    private final AtomicFile file;
    private final String alias;

    Vault(Context context) { this(context,"cloud"); }

    Vault(Context context,String name) {
        alias="heterokb-mobile-v1"+(name.equals("cloud")?"":"-"+name);
        file=new AtomicFile(new File(context.getNoBackupFilesDir(),name+".bin"));
    }

    private KeyStore store() throws Exception {
        KeyStore store=KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        return store;
    }

    private SecretKey key() throws Exception {
        KeyStore store=store();
        if(store.containsAlias(alias)) return (SecretKey)store.getKey(alias,null);
        KeyGenerator gen=KeyGenerator.getInstance("AES","AndroidKeyStore");
        gen.init(new KeyGenParameterSpec.Builder(alias,KeyProperties.PURPOSE_ENCRYPT|KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes("GCM").setEncryptionPaddings("NoPadding").build());
        return gen.generateKey();
    }

    JSONObject load() throws Exception {
        synchronized(Vault.class) {
            if(!file.getBaseFile().exists()) return new JSONObject();
            byte[] data=file.readFully();
            Cipher c=Cipher.getInstance("AES/GCM/NoPadding");
            c.init(Cipher.DECRYPT_MODE,key(),new GCMParameterSpec(128,data,0,12));
            return new JSONObject(new String(c.doFinal(data,12,data.length-12),UTF_8));
        }
    }

    void save(JSONObject data) throws Exception {
        synchronized(Vault.class) {
            Cipher c=Cipher.getInstance("AES/GCM/NoPadding");
            c.init(Cipher.ENCRYPT_MODE,key());
            byte[] payload=c.doFinal(data.toString().getBytes(UTF_8));
            FileOutputStream out=file.startWrite();
            try {
                out.write(c.getIV());
                out.write(payload);
                file.finishWrite(out);
            } catch(IOException e) { file.failWrite(out); throw e; }
        }
    }

    void erase() throws Exception {
        synchronized(Vault.class) {
            store().deleteEntry(alias);
            file.delete();
        }
    }
}

