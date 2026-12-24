package com.heterokb.mobile;

import android.content.*;
import android.content.pm.*;
import android.net.Uri;
import android.provider.Settings;
import java.io.*;
import java.net.URL;
import java.net.HttpURLConnection;
import javax.net.ssl.*;
import java.security.interfaces.ECPublicKey;
import java.security.MessageDigest;
import java.util.*;
import java.util.concurrent.*;
import org.json.*;
import static com.heterokb.mobile.Relay.obj;

/** Pinned HTTPS distribution identity, independent of enrollment and library credentials. */
final class Updates {
    private static final String ROUTE="IZD5KCYG2MSTWCXRRUPL2IV774";
    private static final int CONNECT_MS=8000, DOWNLOAD_MS=30000;
    private static final ExecutorService io=Executors.newSingleThreadExecutor();
    // A slow previous source must not block a new selection or replace its result.
    private static final ExecutorService checks=Executors.newFixedThreadPool(2);
    private Future<?> checking;
    private int generation;
    private JSONObject checked;
    private boolean cached;
    private final Main main;
    private final PackageInfo installed;
    private final SharedPreferences prefs;
    private JSONObject latest;
    private volatile boolean cancelled,busy;
    private boolean awaiting;
    private volatile String phase="idle";
    private int percent;
    Updates(Main main) {
        this.main=main;
        prefs=main.getSharedPreferences("updates",0);
        try {
            installed=main.getPackageManager().getPackageInfo(main.getPackageName(),PackageManager.GET_SIGNING_CERTIFICATES);
        } catch(Exception e) { throw new IllegalStateException(e); }
    }
    private String source() { return prefs.getString("source","auto"); }
    private HttpsURLConnection github(String name,long offset) throws Exception {
        URL url=new URL("https://github.com/Akaisorani/hetero-knowledge-base/releases/latest/download/"+name);
        for(int i=0;i<6;i++) {
            if(!url.getProtocol().equals("https") || url.getUserInfo()!=null || (url.getPort()!=-1 && url.getPort()!=443) ||
                !Arrays.asList("github.com","release-assets.githubusercontent.com","objects.githubusercontent.com").contains(url.getHost()))
                throw new IOException();
            HttpsURLConnection c=(HttpsURLConnection)url.openConnection();
            c.setInstanceFollowRedirects(false);
            c.setUseCaches(false);
            c.setConnectTimeout(CONNECT_MS);
            c.setReadTimeout(name.endsWith(".apk")?DOWNLOAD_MS:CONNECT_MS);
            c.setRequestProperty("Accept-Encoding","identity");
            if(offset>0) c.setRequestProperty("Range","bytes="+offset+"-");
            try {
                int status=c.getResponseCode();
                if(status==HttpURLConnection.HTTP_OK || status==206) return c;
                if(status!=301 && status!=302 && status!=303 && status!=307 && status!=308) throw new IOException();
                url=new URL(url,c.getHeaderField("Location"));
            } catch(Exception e) { c.disconnect();throw e; }
            c.disconnect();
        }
        throw new IOException();
    }
    private HttpsURLConnection connect(String name) throws Exception {
        HttpsURLConnection conn=(HttpsURLConnection)new URL("https://hkb.akaisora.tech/android/"+name).openConnection();
        SSLContext tls=SSLContext.getInstance("TLS");
        tls.init(null,new TrustManager[]{new Relay.Pin(ROUTE)},null);
        conn.setSSLSocketFactory(tls.getSocketFactory());
        conn.setHostnameVerifier((host,session)->{
            try {
                return host.equals("hkb.akaisora.tech") && ROUTE.equals(Relay.routeId(
                    (ECPublicKey)session.getPeerCertificates()[0].getPublicKey()));
            } catch(Exception e) {return false;}
        });
        conn.setConnectTimeout(CONNECT_MS);
        conn.setReadTimeout(name.endsWith(".apk")?DOWNLOAD_MS:CONNECT_MS);
        conn.setUseCaches(false);
        conn.setInstanceFollowRedirects(false);
        conn.setRequestProperty("Accept-Encoding","identity");
        return conn;
    }
    private JSONObject manifest(String selected) throws Exception {
        if("github".equals(selected)) return manifest(true);
        try { return manifest(false); }
        catch(Exception e) {
            if(!"auto".equals(selected)) throw e;
            return manifest(true);
        }
    }
    private JSONObject manifest(boolean gh) throws Exception {
        HttpsURLConnection conn=null;
        try {
            conn=gh?github("android.json",0):connect("current.json");
            if(conn.getResponseCode()!=200 || conn.getContentLengthLong()>8192) throw new IOException();
            try(InputStream in=conn.getInputStream()){
                ByteArrayOutputStream out=new ByteArrayOutputStream();
                byte[] buf=new byte[1024];
                for(int n;(n=in.read(buf))>0;){
                    if(out.size()+n>8192) throw new IOException();
                    out.write(buf,0,n);
                }
                JSONObject meta=new JSONObject(out.toString("UTF-8")).put("source",gh?"github":"sas207");
                validate(meta);
                return meta;
            }
        } catch(Exception e) {
            failure(gh,"manifest",e);
            throw e;
        } finally {if(conn!=null) conn.disconnect();}
    }
    private static void failure(boolean github,String stage,Exception e) {
        // Exception messages can include signed redirect URLs.
        android.util.Log.w("HKBUpdate",(github?"github":"sas207")+" "+stage+" "+e.getClass().getSimpleName());
    }
    // Selection, cache and completion are serialized on the activity thread.
    void check(boolean manual) {
        if(busy || main.isDestroyed() || checking!=null ||
            (!manual && latest!=null && !"available".equals(phase))) return;
        if(main.getPackageName().endsWith(".test")) { report("test");return; }
        String selected=source();
        long age=System.currentTimeMillis()-prefs.getLong("checked",0);
        if(!manual && age>=0 && age<6*3600000L) {
            try {
                JSONObject meta=new JSONObject(prefs.getString("meta","{}"));
                // Retry the primary on resume if an earlier automatic check fell back.
                if(selected.equals(meta.optString("source")) ||
                    ("auto".equals(selected) && "sas207".equals(meta.optString("source")))) {
                    accept(meta,true);
                    return;
                }
            } catch(JSONException ignored) {}
        }
        latest=null;
        checked=null;
        cached=false;
        int ticket=++generation;
        report("checking");
        checking=checks.submit(()->{
            try {
                JSONObject meta=manifest(selected);
                main.runOnUiThread(()->complete(ticket,meta));
            } catch(Exception e) { main.runOnUiThread(()->complete(ticket,null)); }
        });
    }
    private void complete(int ticket,JSONObject meta) {
        if(ticket!=generation || main.isDestroyed()) return;
        checking=null;
        if(meta!=null) try {
            accept(meta,false);
            return;
        } catch(JSONException ignored) {}
        report("unreachable");
    }
    private static void validate(JSONObject meta) throws JSONException {
        long code=meta.getLong("code");
        if(code<1 || !meta.getString("sha256").matches("[a-f0-9]{64}") ||
            meta.getLong("bytes")<1 || meta.getLong("bytes")>200000000 ||
            !meta.getString("name").matches("[0-9.]{1,24}")) throw new JSONException("Invalid release");
    }
    private void accept(JSONObject meta,boolean fromCache) throws JSONException {
        if(fromCache) validate(meta);
        if(!fromCache) prefs.edit().putLong("checked",System.currentTimeMillis())
            .putString("meta",meta.toString()).apply();
        checked=meta;
        cached=fromCache;
        latest=meta.getLong("code")>installed.getLongVersionCode()?meta:null;
        if(latest==null) io.execute(()->UpdateFile.apk(main).delete());
        report(latest!=null?"available":"current");
    }
    private synchronized void report(String state) {
        phase=state;
        try {
            main.send("updateState("+obj("current",installed.versionName,"phase",phase,
                "meta",latest,"source",source(),"percent",percent,"cached",cached,
                "via",checked==null?null:checked.optString("source"),
                "version",checked==null?null:checked.optString("name"))+")");
        } catch(JSONException ignored) {}
    }
    void action(String op) {
        if("status".equals(op)){report(phase);return;}
        if("cancel".equals(op)){cancelled=true;return;}
        if(busy) return;
        if(Arrays.asList("auto","sas207","github").contains(op)) {
            if(checking!=null) {
                checking.cancel(false);
                checking=null;
            }
            prefs.edit().putString("source",op).remove("checked").remove("meta").apply();
            check(true);return;
        }
        if("check".equals(op)){check(true);return;}
        if(!"download".equals(op) || !main.hasWindowFocus() || latest==null || MeetingService.current!=null) return;
        cancelled=false;
        busy=true;
        percent=0;
        report("downloading");
        io.execute(()->{
            try {
                File file=UpdateFile.apk(main);
                if(!file.isFile() || !valid(file)){
                    file.delete();
                    download(file);
                }
                if(!cancelled) {
                    report("ready");
                    main.runOnUiThread(this::install);
                } else report("available");
            } catch(Exception e) {report(cancelled?"available":"failed");}
            finally {busy=false;}
        });
    }
    private boolean valid(File file) throws Exception {
        if(file.length()!=latest.getLong("bytes")) return false;
        MessageDigest sha=MessageDigest.getInstance("SHA-256");
        byte[] buf=new byte[65536];
        try(InputStream in=new FileInputStream(file)){
            for(int n;(n=in.read(buf))>0;) sha.update(buf,0,n);
        }
        if(!String.format(Locale.ROOT,"%064x",new java.math.BigInteger(1,sha.digest())).equals(latest.getString("sha256"))) return false;
        PackageInfo apk=main.getPackageManager().getPackageArchiveInfo(file.getPath(),PackageManager.GET_SIGNING_CERTIFICATES);
        return apk!=null && installed.packageName.equals(apk.packageName)
            && apk.getLongVersionCode()==latest.getLong("code") && apk.getLongVersionCode()>installed.getLongVersionCode()
            && apk.versionName.equals(latest.getString("name")) && apk.signingInfo!=null
            && Arrays.equals(apk.signingInfo.getApkContentsSigners(),installed.signingInfo.getApkContentsSigners());
    }
    private void download(File target) throws Exception {
        String digest=latest.getString("sha256");
        long total=latest.getLong("bytes");
        File part=new File(main.getCacheDir(),"update.part.apk");
        if(!digest.equals(prefs.getString("partial","")) || part.length()>total) {
            if(part.exists() && !part.delete()) throw new IOException();
            prefs.edit().putString("partial",digest).apply();
        }
        boolean auto="auto".equals(source()), gh="github".equals(latest.optString("source"));
        boolean tlsFailed=false;
        for(int attempt=0;part.length()<total;attempt++){
            if(cancelled || main.isDestroyed()) throw new InterruptedIOException();
            long count=part.length();
            HttpsURLConnection conn=null;
            try {
                conn=gh?github("heterokb-android.apk",count):connect(digest+".apk");
                if(!gh && count>0) conn.setRequestProperty("Range","bytes="+count+"-");
                int code=conn.getResponseCode();
                if(code==200) count=0;
                else if(code!=206 || !("bytes "+count+"-"+(total-1)+"/"+total).equals(conn.getHeaderField("Content-Range")))
                    throw new IOException();
                long length=conn.getContentLengthLong();
                if(length>=0 && length!=total-count) throw new IOException();
                try(InputStream in=conn.getInputStream();OutputStream out=new FileOutputStream(part,count>0)){
                    byte[] block=new byte[65536];
                    while(count<total){
                        if(cancelled || main.isDestroyed()) throw new InterruptedIOException();
                        int n=in.read(block);
                        if(n<1 || count+n>total) throw new EOFException();
                        out.write(block,0,n);
                        count+=n;
                        int next=(int)(100*count/total);
                        if(next!=percent) {percent=next;report("downloading");}
                    }
                }
            } catch(IOException error) {
                if(cancelled || main.isDestroyed()) throw error;
                failure(gh,"package",error);
                if(attempt>=3) throw error;
                // Never retry a rejected TLS identity. In auto mode the other
                // source must still serve exactly the same signed APK.
                if(error instanceof SSLException) {
                    if(!auto || tlsFailed) throw error;
                    gh=!gh;
                    tlsFailed=true;
                } else if(auto && !tlsFailed) gh=!gh;
                Thread.sleep(500L<<attempt);
            } finally {if(conn!=null) conn.disconnect();}
        }
        if(!valid(part)){part.delete();throw new IOException();}
        if(!part.renameTo(target)) throw new IOException();
    }
    private void install(){
        if(main.isDestroyed() || !main.hasWindowFocus() || MeetingService.current!=null || cancelled) return;
        try {
            if(!main.getPackageManager().canRequestPackageInstalls()){
                awaiting=true;
                report("permission");
                main.startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:"+main.getPackageName())));
                return;
            }
            main.startActivity(new Intent(Intent.ACTION_VIEW)
                .setDataAndType(UpdateFile.uri(main),"application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION));
        } catch(RuntimeException e) { awaiting=false;report("failed"); }
    }
    void focus(){
        if(awaiting){
            awaiting=false;
            if(main.getPackageManager().canRequestPackageInstalls()) action("download");
        }
    }
}
