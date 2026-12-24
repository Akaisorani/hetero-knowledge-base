package com.heterokb.mobile;

import android.content.Context;
import java.util.*;
import java.security.SecureRandom;
import javax.crypto.*;
import javax.crypto.spec.*;
import org.json.*;
import static java.nio.charset.StandardCharsets.UTF_8;
import static com.heterokb.mobile.Relay.*;

// Access only while holding the owning store's monitor.
abstract class RecordCipher {
    private final Vault vault;
    private SecretKey key;
    private static final SecureRandom random=new SecureRandom();

    RecordCipher(Context c,String name) { vault=new Vault(c,name); }
    final void eraseKey() throws Exception { vault.erase(); key=null; }

    private SecretKey key() throws Exception {
        if(key==null) {
            JSONObject k=vault.load();
            if(!k.has("key")) {
                byte[] raw=new byte[32];
                random.nextBytes(raw);
                k.put("key",Base64.getEncoder().encodeToString(raw));
                vault.save(k);
            }
            key=new SecretKeySpec(Base64.getDecoder().decode(k.getString("key")),"AES");
        }
        return key;
    }

    final byte[] seal(String id,JSONObject item) throws Exception {
        return sealBytes(id,item.toString().getBytes(UTF_8));
    }

    final byte[] sealBytes(String id,byte[] input) throws Exception {
        Cipher c=Cipher.getInstance("AES/GCM/NoPadding");
        c.init(Cipher.ENCRYPT_MODE,key());
        c.updateAAD(id.getBytes(UTF_8));
        byte[] all=Arrays.copyOf(c.getIV(),12+c.getOutputSize(input.length));
        c.doFinal(input,0,input.length,all,12);
        return all;
    }

    final JSONObject open(String id,byte[] data) throws Exception {
        return new JSONObject(new String(openBytes(id,data),UTF_8));
    }

    final byte[] openBytes(String id,byte[] data) throws Exception {
        Cipher c=Cipher.getInstance("AES/GCM/NoPadding");
        c.init(Cipher.DECRYPT_MODE,key(),new GCMParameterSpec(128,data,0,12));
        c.updateAAD(id.getBytes(UTF_8));
        return c.doFinal(data,12,data.length-12);
    }

}
