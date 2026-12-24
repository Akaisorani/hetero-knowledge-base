package com.heterokb.mobile;

import android.app.*;
import android.content.*;
import android.os.*;

import android.view.*;
import android.webkit.*;
import android.widget.FrameLayout;
import java.io.*;
import java.util.*;
import java.util.concurrent.*;
import org.json.*;

public class Main extends Activity {
    private WebView web;
    private Client client;
    private Updates updates;
    private Speech speech;
    private ClipPlayer player;
    private String bindSession;
    private int bindToken;
    private String shared,exportId;
    private final PhotoCapture photos=new PhotoCapture(this);
    private String photoResult;
    private boolean ready,showCurrent;
    private static final int FILE=82,LIVE=83;
    private boolean useCloud,selective,conference,review,far,proofread,gpu,dialogue;
    private String hints="",resumeId="";
    final ExecutorService vision=Executors.newSingleThreadExecutor();
    private final ExecutorService local=Executors.newSingleThreadExecutor();
    private final ExecutorService evidence=Executors.newFixedThreadPool(2);
    private final ExecutorService cache=Executors.newSingleThreadExecutor();

    private final ExecutorService worker=Executors.newSingleThreadExecutor();
    private static final String ORIGIN="https://mobile.invalid/";

    @Override public void onCreate(Bundle bundle) {
        super.onCreate(bundle);
        photos.restore(bundle);
        speech=new Speech(this);
        updates=new Updates(this);
        player=new ClipPlayer(this);
        client=new Client(new Vault(this));
        WebView.setWebContentsDebuggingEnabled(getPackageName().endsWith(".test"));
        web=new WebView(this);
        FrameLayout frame=new FrameLayout(this);
        frame.addView(web);
        setContentView(frame);
        if(Build.VERSION.SDK_INT>=30) {
            getWindow().setDecorFitsSystemWindows(false);
            frame.setOnApplyWindowInsetsListener((v,i)->{
                android.graphics.Insets inset=i.getInsets(WindowInsets.Type.systemBars()|
                    WindowInsets.Type.displayCutout()|WindowInsets.Type.ime());
                v.setPadding(inset.left,inset.top,inset.right,inset.bottom);
                return WindowInsets.CONSUMED;
            });
        }
        getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR|
            View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
        web.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        WebSettings settings=web.getSettings();
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setJavaScriptEnabled(true);
        settings.setBlockNetworkLoads(true);
        settings.setCacheMode(WebSettings.LOAD_NO_CACHE);
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view,WebResourceRequest request) { return true; }
            @Override public WebResourceResponse shouldInterceptRequest(WebView view,WebResourceRequest req) {
                String url=req.getUrl().toString();
                if(url.startsWith(ORIGIN)) {
                    String file=url.substring(ORIGIN.length());
                    if(file.matches("photo/[0-9a-f-]{36}")) {
                        try {
                            WebResourceResponse response=new WebResourceResponse("image/jpeg",null,
                                new ByteArrayInputStream(photos.image(file.substring(6))));
                            response.setResponseHeaders(Collections.singletonMap("Cache-Control","no-store"));
                            return response;
                        } catch(Exception ignored) { return new WebResourceResponse("text/plain","utf-8",null); }
                    }
                    String type=file.equals("index.html")?"text/html":file.equals("app.css")?"text/css":
                        (file.equals("photos.js") || file.equals("app.js") || file.equals("meetings.js") || file.equals("sources.js") || file.equals("evidence.js") || file.equals("voice.js"))?"application/javascript":null;
                    if(type!=null) try {
                        return new WebResourceResponse(type,"utf-8",getAssets().open(file));
                    } catch(IOException ignored) {}
                }
                return new WebResourceResponse("text/plain","utf-8",null);
            }
        });
        web.addJavascriptInterface(new Bridge(),"Mobile");
        receive(getIntent());
        web.loadUrl(ORIGIN+"index.html");
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        receive(intent);
    }

    private void receive(Intent intent) {
        if(MeetingService.OPEN.equals(intent.getAction())) {
            showCurrent=true;
            deliver();
            return;
        }
        if(!Intent.ACTION_SEND.equals(intent.getAction()) || !"text/plain".equals(intent.getType())) return;
        String text=intent.getStringExtra(Intent.EXTRA_TEXT);
        if(text!=null && !text.trim().isEmpty()) {
            shared=text;
            deliver();
        }
    }

    private void deliver() {
        if(ready && photoResult!=null) {
            send("photoReady("+photoResult+")");
            photoResult=null;
        }
        if(ready && showCurrent) {
            showCurrent=false;
            send("showCurrentTask()");
        }
        if(ready && shared!=null) {
            send("shareText("+JSONObject.quote(shared)+")");
            shared=null;
        }
    }

    void send(String js) {
        runOnUiThread(()->{ if(!isDestroyed()) web.evaluateJavascript(js,null); });
    }

    class Bridge {
        @JavascriptInterface public int micLevel() {
            LiveInput input=MeetingService.captureState;
            return input==null?0:input.level;
        }
        @JavascriptInterface public String currentTask() {
            String id=MeetingService.current;
            return id==null?"":(MeetingService.captureState!=null?"live:":"file:")+id;
        }
        @JavascriptInterface public void takePhoto(boolean camera,boolean search) {
            runOnUiThread(()->{
                if(!isDestroyed() && hasWindowFocus()) photos.launch(camera,search);
            });
        }
        @JavascriptInterface public void grantSource(String source) {
            runOnUiThread(()->{
                if(!isDestroyed() && hasWindowFocus()) PhoneSources.ask(Main.this,source);
            });
        }
        @JavascriptInterface public void preview(String session,int token,long start,long end,boolean reselect) {
            runOnUiThread(()->{
                if(isDestroyed() || !hasWindowFocus()) return;
                if(!reselect && player.matches(session)) {
                    player.play(token,start,end);
                    return;
                }
                bindSession=session;
                bindToken=token;
                try {
                    startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT)
                        .addCategory(Intent.CATEGORY_OPENABLE).setType("audio/*"),85);
                } catch(ActivityNotFoundException e) { send("clipState("+token+",'error')"); }
            });
        }
        @JavascriptInterface public void stopPreview() { runOnUiThread(()->player.stop(false)); }
        @JavascriptInterface public void updateApp(String op) {
            runOnUiThread(()->updates.action(op));
        }
        @JavascriptInterface public void ready() {
            runOnUiThread(()->{ ready=true; deliver(); updates.check(false); });
        }
        @JavascriptInterface public String uuid() { return UUID.randomUUID().toString(); }
        @JavascriptInterface public void request(int id,String op,String json) {
            ExecutorService queue=op.equals("sessions")?cache:op.equals("analyzePhoto")?vision:
                (op.equals("phone") || op.equals("photo"))?local:
                (op.equals("citation") || op.equals("version"))?evidence:worker;
            queue.execute(()->{
                String error;
                try {
                    JSONObject a=new JSONObject(json);
                    JSONObject result;
                    switch(op) {
                        case "version": result=new Client(new Vault(Main.this)).run("version",a); break;
                        case "citation": result=new Client(new Vault(Main.this)).run("read",a); break;
                        case "analyzePhoto": case "photo": result=photos.handle(a); break;
                        case "uploadPhotoText":
                            PhoneStore.get(Main.this).uploadPhotoText(client,a.getString("id"));
                            result=new JSONObject(); break;
                        case "phone": result=PhoneStore.get(Main.this).handle(a); break;
                        case "keepAll":
                            LiveInput input=MeetingService.captureState;
                            if(input==null || !input.session.equals(a.getString("session")))
                                throw new Relay.Failure("采集已结束");
                            result=client.keepAll();
                            input.selective=false;
                            break;
                        case "sessions": result=MeetingStore.get(Main.this).query(a); break;
                        case "reviseLine":
                            MeetingStore.get(Main.this).revise(a.getString("id"),a.getString("text"),a.getInt("voice"));
                            result=new JSONObject(); break;
                        case "renameSession":
                            MeetingStore.get(Main.this).rename(a.getString("id"),a.getJSONObject("names"));
                            result=new JSONObject(); break;
                        case "removeSession":
                            String removed=a.getString("id");
                            MeetingStore.get(Main.this).remove(removed);
                            runOnUiThread(()->{if(player.matches(removed)) player.bind(null,null);});
                            result=new JSONObject(); break;
                        case "uploadChapter":
                            MeetingStore.get(Main.this).chapter(client,a);
                            result=new JSONObject(); break;
                        case "uploadLine":
                            MeetingStore.get(Main.this).upload(client,a.getString("id"),a.optString("kind"));
                            result=new JSONObject(); break;
                        default:
                            if(op.equals("erase")) {
                                MeetingStore.get(Main.this).clear();
                                photos.clear();
                                PhoneStore.get(Main.this).erase();
                                runOnUiThread(()->player.bind(null,null));
                            }
                            result=client.run(op,a);
                    }
                    send("reply("+id+",null,"+result+")");
                    return;
                } catch(Relay.Failure e) { error=e.getMessage(); }
                catch(javax.net.ssl.SSLException e) { error="安全连接校验失败，请核对服务器身份"; }
                catch(java.net.UnknownHostException e) { error="无法解析网关，请检查网络"; }
                catch(IOException e) { error="连接中断，请检查网络和网关后重试"; }
                catch(Exception e) { error="无法处理数据，请检查客户端和服务器版本"; }
                send("reply("+id+","+JSONObject.quote(error)+")");
            });
        }
        @JavascriptInterface public int modelStatus(boolean en) {
            return Models.get(en).status(Main.this);
        }
        @JavascriptInterface public void fetchModel(boolean en,boolean stop) {
            Models.get(en).download(Main.this,stop);
        }
        @JavascriptInterface public void meetingOptions(boolean cloud,boolean room,boolean ai,String terms,boolean workstation,boolean turns) {
            runOnUiThread(()->{
                review=cloud || workstation;
                gpu=workstation;
                dialogue=turns;
                proofread=review && ai;
                far=room;
                hints=terms.substring(0,Math.min(terms.length(),600));
            });
        }
        @JavascriptInterface public void transcribe(int id,boolean file,boolean enhanced) {
            runOnUiThread(()->{
                if(isDestroyed()) return;
                if(file && MeetingService.current!=null) send("meetingStarted(null,'已有转写任务')");
                else if(modelStatus(enhanced)!=100) send("speechEvent("+id+",'error','请先下载语音模型',0)");
                else if(hasWindowFocus() && file) {
                    conference=enhanced;
                    try {
                        startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT)
                            .addCategory(Intent.CATEGORY_OPENABLE).setType("audio/*"),FILE);
                    } catch(ActivityNotFoundException e) {
                        send("speechEvent("+id+",'error','文件选择器不可用',0)");
                    }
                }
                else if(hasWindowFocus()) speech.begin(id);
                else send("speechEvent("+id+",'error','请回到前台后重新开始',0)");
            });
        }
        @JavascriptInterface public void exportSession(String id) {
            runOnUiThread(()->{
                exportId=id;
                try {
                    startActivityForResult(new Intent(Intent.ACTION_CREATE_DOCUMENT)
                        .addCategory(Intent.CATEGORY_OPENABLE).setType("text/plain")
                        .putExtra(Intent.EXTRA_TITLE,"HeteroKB-"+System.currentTimeMillis()+".txt"),84);
                } catch(ActivityNotFoundException e) { send("toast('没有可用的文件选择器')"); }
            });
        }
        @JavascriptInterface public void listen(boolean auto,boolean usefulOnly,String resume) {
            runOnUiThread(()->{
                if(isDestroyed()) return;
                if(!hasWindowFocus()) { send("meetingStarted(null,'请回到前台后重新开始')"); return; }
                if(modelStatus(false)!=100) { send("meetingStarted(null,'请先下载五语模型')"); return; }
                resumeId=resume;
                useCloud=auto;
                selective=usefulOnly;
                List<String> ask=new ArrayList<>();
                ask.add(android.Manifest.permission.RECORD_AUDIO);
                if(Build.VERSION.SDK_INT>=33) ask.add(android.Manifest.permission.POST_NOTIFICATIONS);
                ask.removeIf(name->checkSelfPermission(name)==0);
                if(ask.isEmpty()) launch(null);
                else requestPermissions(ask.toArray(new String[0]),LIVE);
            });
        }
        @JavascriptInterface public void stopSession() {
            runOnUiThread(()->{
                if(MeetingService.current!=null) startService(new Intent(Main.this,MeetingService.class).setAction("stop"));
            });
        }
        @JavascriptInterface public void stopVoice(boolean cancel) {
            runOnUiThread(()->{ if(cancel) speech.cancel(); else speech.stop(); });
        }
        @JavascriptInterface public void copy(String text) {
            runOnUiThread(()->{
                ClipData data=ClipData.newPlainText("Hetero KB",text);
                PersistableBundle meta=new PersistableBundle();
                meta.putBoolean("android.content.extra.IS_SENSITIVE",true);
                data.getDescription().setExtras(meta);
                getSystemService(ClipboardManager.class).setPrimaryClip(data);
            });
        }
        @JavascriptInterface public void closeApp() { runOnUiThread(()->moveTaskToBack(true)); }
    }

    @Override protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        photos.saveState(out);
    }

    @Override protected void onActivityResult(int request,int result,Intent data) {
        super.onActivityResult(request,result,data);
        if(request==PhotoCapture.CAMERA || request==PhotoCapture.PICK) {
            local.execute(()->{
                String id=photos.receive(request,result,data);
                if(id!=null) runOnUiThread(()->{
                    photoResult=JSONObject.quote(id)+","+photos.searching;
                    deliver();
                });
            });
            return;
        }
        if(PhoneSources.folderRequest(request)) {
            worker.execute(()->{
                try {
                    if(result==RESULT_OK && data!=null && data.getData()!=null)
                        PhoneStore.get(this).folder(request,data.getData());
                    send("phoneRefresh()");
                } catch(Relay.Failure e) { send("toast("+JSONObject.quote(e.getMessage())+")"); }
                catch(Exception e) { send("toast('无法保留目录授权，请改选本机子目录')"); }
            });
        }
        if(request==84 && result==RESULT_OK && data!=null && data.getData()!=null && exportId!=null) {
            String id=exportId;
            android.net.Uri uri=data.getData();
            if(!"content".equals(uri.getScheme())) return;
            cache.execute(()->{
                try(Writer out=new BufferedWriter(new OutputStreamWriter(getContentResolver().openOutputStream(uri,"wt"),"UTF-8"))) {
                    MeetingStore.get(this).exportText(id,out);
                } catch(Exception e) { send("toast('导出失败，请检查目标目录')");return; }
                send("toast('已导出文字记录')");
            });
        }
        if(request==85) {
            android.net.Uri uri=result==RESULT_OK && data!=null ? data.getData() : null;
            if(uri!=null && "content".equals(uri.getScheme()) && bindSession!=null) {
                player.bind(bindSession,uri);
                send("clipState("+bindToken+",'ready')");
            } else send("clipState("+bindToken+",'idle')");
            bindSession=null;
        }
        if(request==FILE) {
            android.net.Uri uri=result==RESULT_OK && data!=null ? data.getData() : null;
            if(uri==null || !"content".equals(uri.getScheme())) send("meetingStarted(null,'')");
            else launch(uri);
        }
    }

    private void launch(android.net.Uri uri) {
        if(MeetingService.current!=null) { send("meetingStarted(null,'已有转写任务')"); return; }
        MeetingService.channel(this);
        if(uri==null && (checkSelfPermission(android.Manifest.permission.RECORD_AUDIO)!=0 ||
            !MeetingService.visible(this))) {
            send("meetingStarted(null,'持续采集需要录音权限和可见通知')");
            return;
        }
        boolean resume=uri==null && !resumeId.isEmpty();
        String id=resume?resumeId:UUID.randomUUID().toString();
        resumeId="";
        Intent start=new Intent(this,MeetingService.class).putExtra("id",id).putExtra("resume",resume)
            .putExtra("review",review).putExtra("gpu",gpu).putExtra("dialogue",dialogue)
            .putExtra("proofread",proofread).putExtra("far",far).putExtra("terms",hints);
        review=far=gpu=dialogue=proofread=false;
        hints="";
        if(uri!=null) start.setData(uri).putExtra("conference",conference);
        else start.putExtra("auto",useCloud).putExtra("selective",selective);
        try {
            speech.beforeMeeting();
            startForegroundService(start);
            if(uri!=null) player.bind(id,uri);
            if(!resume) worker.execute(()->{
                try {
                    client.rememberSpeech(uri==null,start);
                    send("profile.speech="+client.run("profile",new JSONObject()).getJSONObject("speech"));
                } catch(Exception e) { send("toast('未能保存本次语音设置')"); }
            });
            send("meetingStarted("+JSONObject.quote(id)+",'')");
        } catch(RuntimeException e) {
            send("meetingStarted(null,'无法启动前台服务，请检查权限')");
        }
    }

    @Override public void onRequestPermissionsResult(int request,String[] names,int[] grants) {
        super.onRequestPermissionsResult(request,names,grants);
        if(request==PhoneSources.PERMISSION) send("phoneRefresh()");
        if(request==LIVE) launch(null);
        if(request==Speech.MIC) speech.permission(grants.length>0 && grants[0]==0);
    }

    @Override protected void onResume() {
        super.onResume();
        if(ready) updates.check(false);
    }

    @Override public void onWindowFocusChanged(boolean focus) {
        super.onWindowFocusChanged(focus);
        if(focus && ready && updates!=null) updates.focus();
    }

    @Override protected void onPause() {
        player.stop(false);
        super.onPause();
    }

    @Override protected void onStop() {
        speech.background();
        super.onStop();
    }

    @Override public void onBackPressed() { send("back()"); }
    @Override protected void onDestroy() {
        player.stop(false);
        speech.close();
        worker.shutdownNow();
        cache.shutdownNow();
        vision.shutdownNow();
        local.shutdownNow();
        evidence.shutdownNow();
        web.destroy();
        super.onDestroy();
    }
}
