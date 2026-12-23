package com.heterokb.mobile;

import android.app.*;
import org.json.JSONObject;
import android.widget.Toast;
import android.content.*;
import android.content.pm.ServiceInfo;
import android.media.*;
import android.os.*;
import android.net.Uri;
import java.util.*;
import java.util.concurrent.*;
import static android.media.AudioFormat.*;

/** User-started foreground transcription. No boot receiver or automatic restart. */
public final class MeetingService extends Service implements VoiceGate.Sink {
    static volatile String current;
    static final String OPEN="com.heterokb.mobile.SHOW_MEETING";
    static volatile LiveInput captureState;
    private LiveInput input;
    // Share the existing microphone with short dictation without blocking the live reader.
    static volatile BlockingQueue<short[]> dictation;
    static volatile boolean auto;
    static volatile long position;
    static final String CHANNEL="meeting";
    static final int ID=309;
    private volatile boolean stop,done;
    private volatile int dropped;
    private volatile long elapsed,checks;
    private volatile String problem;
    private long offset,priorChecks,began,lastUpdate,notificationCheck;
    private int count;
    private String session;
    private boolean initialized,live,conference,review,proofread,far,gpu,dialogue;
    private Domain domain;
    private Client reviewer;
    private long retryAfter;
    private final ThreadPoolExecutor reviews=new ThreadPoolExecutor(1,1,0,TimeUnit.SECONDS,new ArrayBlockingQueue<>(2));
    private FileAudio file;
    private Interpreter engine;
    private MeetingStore store;
    private PowerManager.WakeLock lock;
    private final ExecutorService reader=Executors.newSingleThreadExecutor();
    private final ThreadPoolExecutor inference=new ThreadPoolExecutor(1,1,0,TimeUnit.SECONDS,new ArrayBlockingQueue<>(12));
    private final ThreadPoolExecutor uploader=new ThreadPoolExecutor(1,1,0,TimeUnit.SECONDS,new ArrayBlockingQueue<>(32));
    private final LinkedHashMap<String,Long> recent=new LinkedHashMap<>();
    private Client client;
    private long lastVoice;

    static void channel(Context c) {
        NotificationManager nm=c.getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel(CHANNEL,"会议与随身采集",NotificationManager.IMPORTANCE_LOW));
    }

    static boolean visible(Context c) {
        NotificationManager nm=c.getSystemService(NotificationManager.class);
        NotificationChannel channel=nm.getNotificationChannel(CHANNEL);
        return nm.areNotificationsEnabled() && channel!=null && channel.getImportance()!=0;
    }

    private Notification notification() {
        PendingIntent open=PendingIntent.getActivity(this,0,new Intent(this,Main.class).setAction(OPEN),PendingIntent.FLAG_IMMUTABLE);
        PendingIntent end=PendingIntent.getService(this,1,new Intent(this,MeetingService.class).setAction("stop"),PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder builder=new Notification.Builder(this,CHANNEL)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now).setContentIntent(open)
            .setContentTitle(live?"Hetero KB · 麦克风采集中":"Hetero KB · 会议转写中")
            .setContentText(review?(auto?"云端复核与自动写入已开启":"云端复核已开启"):auto?"自动写入个人库已开启":"仅本机处理 · 点按查看")
            .setOngoing(true).setOnlyAlertOnce(true).setVisibility(Notification.VISIBILITY_PRIVATE)
            .addAction(new Notification.Action.Builder(null,"停止",end).build());
        if(Build.VERSION.SDK_INT>=31) builder.setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE);
        return builder.build();
    }

    @Override public int onStartCommand(Intent intent,int flags,int startId) {
        if(intent==null || "stop".equals(intent.getAction())) {
            stop=true;
            if(session==null) stopSelf();
            return START_NOT_STICKY;
        }
        if(session!=null) return START_NOT_STICKY;
        Uri uri=intent.getData();
        live=uri==null;
        conference=!live && intent.getBooleanExtra("conference",false);
        review=intent.getBooleanExtra("review",false);
        gpu=review && intent.getBooleanExtra("gpu",false);
        dialogue=conference && intent.getBooleanExtra("dialogue",false);
        proofread=intent.getBooleanExtra("proofread",false);
        far=intent.getBooleanExtra("far",false);
        domain=new Domain(intent.getStringExtra("terms")==null?"":intent.getStringExtra("terms"));
        session=intent.getStringExtra("id");
        position=0;
        if(live) input=new LiveInput(session,intent.getBooleanExtra("selective",false));
        captureState=input;
        current=session;
        auto=live && intent.getBooleanExtra("auto",false);
        began=SystemClock.elapsedRealtime();
        try {
            channel(this);
            int type=live?ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE:
                (Build.VERSION.SDK_INT>=35 ? ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROCESSING:ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
            startForeground(ID,notification(),Build.VERSION.SDK_INT==29 && live?0:type);
            store=MeetingStore.get(this);
            if(live) input.options=Relay.obj("auto",auto,"review",review,"gpu",gpu,"proofread",proofread,"far",far);
            if(live && intent.getBooleanExtra("resume",false)) {
                long[] prior=store.resume(session,input);
                position=elapsed=offset=prior[0];
                checks=priorChecks=prior[1];
                dropped=(int)prior[2];
                began-=prior[3];
                count=(int)prior[4];
            } else store.begin(session,live);
            initialized=true;
            if(auto) client=new Client(new Vault(this));
            lock=getSystemService(PowerManager.class).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK,"HeteroKB:voice");
            lock.setReferenceCounted(false);
            if(!live) lock.acquire(6*3600000L);
            if(review) reviewer=new Client(new Vault(this));
            engine=new Interpreter(this,this::line,conference,review,dialogue,live?session:null);
            reader.execute(()->process(uri));
        } catch(Exception e) {
            problem="failed";
            Toast.makeText(this,"无法启动，请检查权限、通知或存储空间",Toast.LENGTH_LONG).show();
            finish();
        }
        return START_NOT_STICKY;
    }

    private void process(Uri uri) {
        try(VoiceGate gate=new VoiceGate(getAssets(),this,conference,dialogue,input)) {
            if(live) capture(gate);
            else {
                file=new FileAudio(this);
                file.decode(uri,gate);
            }
            gate.finish();
            if(!stop && !live) store.regroup(session,engine.regroup());
        } catch(CancellationException e) {
            stop=true;
        } catch(Exception | LinkageError | OutOfMemoryError e) {
            problem="failed";
        } finally {
            inference.shutdown();
            try {
                if(!inference.awaitTermination(120,TimeUnit.SECONDS)) problem="failed";
                reviews.shutdown();
                if(!reviews.awaitTermination(55,TimeUnit.SECONDS)) reviews.shutdownNow();
                uploader.shutdown();
                uploader.awaitTermination(15,TimeUnit.SECONDS);
            } catch(InterruptedException ignored) { Thread.currentThread().interrupt(); }
            new Handler(getMainLooper()).post(this::finish);
        }
    }

    private void capture(VoiceGate gate) {
        int size=AudioRecord.getMinBufferSize(16000,CHANNEL_IN_MONO,ENCODING_PCM_16BIT);
        if(size<=0) throw new IllegalStateException();
        AudioRecord mic=new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION,16000,
            CHANNEL_IN_MONO,ENCODING_PCM_16BIT,Math.max(size*4,32768));
        short[] data=new short[2048];
        try {
            mic.startRecording();
            while(!stop) {
                int n=mic.read(data,0,data.length);
                if(n<=0 || mic.getRecordingState()!=AudioRecord.RECORDSTATE_RECORDING) throw new IllegalStateException();
                input.observe(mic,data,n,elapsed);
                BlockingQueue<short[]> tap=dictation;
                if(tap!=null) tap.offer(Arrays.copyOf(data,n));
                for(int i=0;i<n;i++) gate.sample(data[i]/32768f);
            }
        } finally { mic.release(); }
    }

    public void tick(long ms,long frames) {
        if(done) throw new CancellationException();
        position=elapsed=offset+ms;
        checks=priorChecks+frames;
        if(!live && stop) throw new CancellationException();
        long now=SystemClock.elapsedRealtime();
        if(live && now-notificationCheck>15000) {
            notificationCheck=now;
            if(!visible(this)) {
                problem="interrupted";
                stop=true;
            }
        }
        if(now-lastUpdate>(live && lastVoice==0 ? 30000 : 1800)) {
            update("running");
            lastUpdate=now;
        }
        if(live && lastVoice>0 && now-lastVoice>60000 && !inference.isShutdown()) {
            lastVoice=0;
            try { inference.execute(engine::close); } catch(RejectedExecutionException ignored) {}
        }
    }

    private void update(String status) {
        store.progress(session,status,elapsed,checks,dropped,file==null?0:file.duration,SystemClock.elapsedRealtime()-began);
    }

    public void speech(long start,float[] samples) {
        lastVoice=SystemClock.elapsedRealtime();
        if(!live) {
            if(stop) throw new CancellationException();
            try { engine.recognize(offset+start,samples); }
            catch(Exception e) { throw new IllegalStateException(e); }
            return;
        }
        input.windows++;
        // AudioRecord must never wait for model inference or network I/O.
        try {
            inference.execute(()->{
                if(done) return;
                try {
                    lock.acquire(45000);
                    engine.recognize(offset+start,samples);
                } catch(Exception | LinkageError | OutOfMemoryError e) {
                    problem="failed";
                    stop=true;
                } finally { input.completed++; if(lock.isHeld()) lock.release(); }
            });
        } catch(RejectedExecutionException e) { dropped++; }
    }

    private JSONObject checkAudio(float[] audio,String terms,String text,String alt) {
        JSONObject data=new JSONObject();
        try {
            if(stop || done || SystemClock.elapsedRealtime()<retryAfter) return data;
            JSONObject result=reviewer.review(audio,terms,text,alt,far,proofread,conference,gpu);
            String other=result.optString("text").trim();
            if(!other.isEmpty() && other.length()<=2400) {
                data.put("heard",other).put("gpu",gpu && result.optBoolean("gpu"));
                String revised=result.optString("revised").trim();
                if((proofread || data.optBoolean("gpu")) && !revised.isEmpty() && revised.length()<=1600 && !revised.equals(text))
                    data.put("revision",revised);
            }
        } catch(Exception e) { retryAfter=SystemClock.elapsedRealtime()+30000; }
        return data;
    }

    private void line(long start,long end,String text,String lang,int voice,float[] audio,String alt) throws Exception {
        if(done) return;
        String terms=domain.observe(text,start);
        boolean ask=review && !stop && Domain.uncertain(text,alt,end-start);
        JSONObject info=Relay.obj("domain",domain.label,"terms",terms,"requested",ask);
        if(!live) {
            if(ask) {
                JSONObject data=checkAudio(audio,terms,text,alt);
                if(data.has("heard")) info.put("heard",data.getString("heard")).put("gpu",data.optBoolean("gpu"));
                if(data.has("revision")) {
                    info.put("initial",text);
                    text=data.getString("revision");
                }
            }
            if(done) return;
            store.append(session,++count,start,end,voice,lang,text,false,info);
            return;
        }
        int before=count;
        boolean selective=input.selective;
        for(String sentence:text.split("(?<=[。！？!?；;])|(?<=\\.)\\s+")) {
            String item=sentence.trim();
            if(item.isEmpty()) continue;
            String category=MeetingStore.highlight(item,selective);
            input.decoded++;
            String key=item.replaceAll("[\\p{P}\\s]","").toLowerCase(Locale.ROOT);
            Long when=recent.put(key,start);
            if(recent.size()>128) recent.remove(recent.keySet().iterator().next());
            boolean duplicate=when!=null && start-when<120000;
            if(duplicate) input.duplicates++;
            if(duplicate || category.isEmpty()) input.filtered++;
            // Every utterance remains in the encrypted local transcript.
            info.put("highlight",duplicate?"":category);
            boolean upload=!stop && auto && (when==null || start-when>=120000);
            String id=store.append(session,++count,start,end,voice,lang,item,upload,info);
            if(id!=null) {
                try {
                    uploader.execute(()->{
                        if(done || stop) return;
                        try { store.upload(client,id,null); }
                        catch(Exception ignored) { /* encrypted pending item stays available for manual retry */ }
                    });
                } catch(RejectedExecutionException ignored) { /* same retry path */ }
            }
        }
        // Keep the prior, stricter audio review boundary for compact mode.
        if(ask && count>before && (!selective || (count==before+1 && !MeetingStore.category(text).isEmpty()
                && !text.matches("(?s).*[。！？!?；;.]\\s*\\S+.*")))) {
            int first=before+1,last=count;
            final String local=text;
            try {
                reviews.execute(()->{
                    JSONObject data=checkAudio(audio,terms,local,alt);
                    if(!done && data.has("heard")) {
                        try { store.candidate(session,first,last,data); }
                        catch(Exception ignored) { /* initial transcript remains authoritative */ }
                    }
                });
            } catch(RejectedExecutionException ignored) { /* bounded backlog, keep first pass */ }
        }
    }

    private void finish() {
        if(done) return;
        done=true;
        if(initialized) {
            update(problem!=null?problem:stop?"stopped":"complete");
            if(input!=null) try { store.captureSummary(session,input.snapshot()); }
            catch(Exception ignored) { /* a summary failure must not keep the microphone open */ }
        }
        if(session!=null && session.equals(current)) { current=null; auto=false; captureState=null; }
        stopForeground(STOP_FOREGROUND_REMOVE);
        stopSelf();
    }

    @Override public void onTimeout(int startId,int type) {
        stop=true;
        problem="interrupted";
        finish();
    }

    @Override public void onDestroy() {
        stop=true;
        if(!done) { problem="interrupted"; finish(); }
        reviews.shutdownNow();
        reader.shutdownNow();
        inference.shutdownNow();
        uploader.shutdownNow();
        if(lock!=null && lock.isHeld()) lock.release();
        if(engine!=null) new Thread(()->{
            try {
                reader.awaitTermination(60,TimeUnit.SECONDS);
                inference.awaitTermination(60,TimeUnit.SECONDS);
                if(reader.isTerminated() && inference.isTerminated()) engine.close();
            } catch(InterruptedException ignored) { Thread.currentThread().interrupt(); }
        },"speech-cleanup").start();
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent i) { return null; }
}

