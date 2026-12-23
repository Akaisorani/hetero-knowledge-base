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
    private static final ExecutorService io=Executors.newSingleThreadExecutor();
    private final Main main;
    private final PackageInfo installed;
    private final SharedPreferences prefs;
    private JSONObject latest;
    private volatile boolean cancelled,busy;
    private boolean awaiting;
    private String phase="idle";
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
            if(!url.getProtocol().equals("https") || (url.getPort()!=-1 && url.getPort()!=443) ||
                !Arrays.asList("github.com","release-assets.githubusercontent.com","objects.githubusercontent.com").contains(url.getHost()))
                throw new IOException();
            HttpsURLConnection c=(HttpsURLConnection)url.openConnection();
            c.setInstanceFollowRedirects(false);
            c.setUseCaches(false);
            c.setConnectTimeout(8000);
            c.setReadTimeout(20000);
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
        conn.setConnectTimeout(8000);
        conn.setReadTimeout(20000);
        conn.setUseCaches(false);
        conn.setInstanceFollowRedirects(false);
        conn.setRequestProperty("Accept-Encoding","identity");
        return conn;
    }
    private JSONObject manifest() throws Exception {
        if("github".equals(source())) return manifest(true);
        try { return manifest(false); }
        catch(Exception e) {
            if(!"auto".equals(source())) throw e;
            return manifest(true);
        }
    }
    private JSONObject manifest(boolean gh) throws Exception {
        HttpsURLConnection conn=gh?github("android.json",0):connect("current.json");
        try {
            if(conn.getResponseCode()!=200 || conn.getContentLengthLong()>8192) throw new IOException();
            try(InputStream in=conn.getInputStream()){
                ByteArrayOutputStream out=new ByteArrayOutputStream();
                byte[] buf=new byte[1024];
                for(int n;(n=in.read(buf))>0;){
                    if(out.size()+n>8192) throw new IOException();
                    out.write(buf,0,n);
                }
                return new JSONObject(out.toString("UTF-8")).put("source",gh?"github":"sas207");
            }
        } finally {conn.disconnect();}
    }
    void check(boolean manual) {
        if(busy || main.isDestroyed() || (!manual && latest!=null && !"available".equals(phase))) return;
        if(main.getPackageName().endsWith(".test")) { report("test");return; }
        long now=System.currentTimeMillis(),age=now-prefs.getLong("checked",0);
        if(!manual && age>=0 && age<6*3600000L){
            try {
                JSONObject meta=new JSONObject(prefs.getString("meta","{}"));
                if(meta.optLong("code")>installed.getLongVersionCode()) {latest=meta;report("available");}
                else {
                    latest=null;
                    if(UpdateFile.apk(main).exists()) io.execute(()->UpdateFile.apk(main).delete());
                    report("current");
                }
            } catch(JSONException ignored) {}
            return;
        }
        busy=true;
        report("checking");
        io.execute(()->{
            try {
                JSONObject meta=manifest();
                boolean newer=meta.getLong("code")>installed.getLongVersionCode();
                if(newer && (!meta.getString("sha256").matches("[a-f0-9]{64}") ||
                    meta.getLong("bytes")<1 || meta.getLong("bytes")>200000000 ||
                    !meta.getString("name").matches("[0-9.]{1,24}"))) throw new IOException();
                if(!newer) UpdateFile.apk(main).delete();
                prefs.edit().putLong("checked",now).putString("meta",meta.toString()).apply();
                latest=newer?meta:null;
                report(newer?"available":"current");
            } catch(Exception e) { report("unreachable"); }
            finally { busy=false; }
        });
    }
    private synchronized void report(String state) {
        phase=state;
        try {
            main.send("updateState("+obj("current",installed.versionName,"phase",phase,
                "meta",latest,"source",source(),"percent",percent)+")");
        } catch(JSONException ignored) {}
    }
    void action(String op) {
        if("status".equals(op)){report(phase);return;}
        if("cancel".equals(op)){cancelled=true;return;}
        if(busy || !main.hasWindowFocus()) return;
        if(Arrays.asList("auto","sas207","github").contains(op)) {
            prefs.edit().putString("source",op).remove("checked").remove("meta").apply();
            latest=null;
            check(true);return;
        }
        if("check".equals(op)){check(true);return;}
        if(!"download".equals(op) || latest==null || MeetingService.current!=null) return;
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
        for(int attempt=0;part.length()<total;attempt++){
            if(cancelled || main.isDestroyed()) throw new InterruptedIOException();
            long count=part.length();
            boolean gh="github".equals(latest.optString("source"));
            if("auto".equals(source()) && attempt%2==1) gh=!gh;
            HttpsURLConnection conn=null;
            try {
                conn=gh?github("heterokb-android.apk",count):connect(digest+".apk");
                if(!gh && count>0) conn.setRequestProperty("Range","bytes="+count+"-");
                int code=conn.getResponseCode();
                if(code==200) count=0;
                else if(code!=206 || !("bytes "+count+"-"+(total-1)+"/"+total).equals(conn.getHeaderField("Content-Range")))
                    throw new IOException();
                if(conn.getContentLengthLong()!=total-count) throw new IOException();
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
                if(cancelled || main.isDestroyed() || attempt>=3 || error instanceof SSLException) throw error;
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
