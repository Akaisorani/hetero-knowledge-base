package com.heterokb.mobile;

import android.Manifest;
import android.content.pm.PackageManager;
import android.media.*;
import android.os.Handler;
import android.os.Looper;
import com.k2fsa.sherpa.onnx.*;
import java.io.IOException;
import java.util.Arrays;
import java.util.concurrent.*;
import org.json.JSONObject;

/** Activity-owned offline service. Never gives the WebView a file handle or PCM data. */
final class Speech {
    static final int MIC=81;
    private static final int RATE=16000;
    private final Main activity;
    private final Handler ui=new Handler(Looper.getMainLooper());
    private final ExecutorService worker=Executors.newSingleThreadExecutor();
    private OfflineRecognizer model; // accessed only on worker
    private final Runnable release=()->worker.execute(this::unload);
    private Job active;

    Speech(Main activity) { this.activity=activity; }

    private static final class Job {
        final int id;
        volatile boolean stop,cancelled,recording;
        Job(int id) { this.id=id; }
        void check() {
            if(cancelled) throw new CancellationException();
        }
    }

    void begin(int id) {
        cancel();
        active=new Job(id);
        if(activity.checkSelfPermission(Manifest.permission.RECORD_AUDIO)!=PackageManager.PERMISSION_GRANTED) {
            activity.requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO},MIC);
        } else run(active);
    }

    void permission(boolean granted) {
        if(active==null) return;
        if(granted) run(active);
        else event(active,"error","没有麦克风权限，可在设置中允许录音或直接选择音频文件",0);
    }

    void stop() { if(active!=null) active.stop=true; }

    void cancel() {
        if(active!=null) active.cancelled=true;
        active=null;
    }

    void background() {
        if(active!=null && active.recording) {
            int id=active.id;
            cancel();
            activity.send("speechEvent("+id+",'error','已停止录音，请在前台重新开始',0)");
        }
    }

    void beforeMeeting() {
        cancel();
        ui.removeCallbacks(release);
        worker.execute(this::unload);
    }

    void close() {
        cancel();
        ui.removeCallbacks(release);
        worker.execute(this::unload);
        worker.shutdown();
    }

    private void unload() {
        if(model!=null) { model.release(); model=null; }
    }

    private void event(Job job,String type,String text,int value) {
        ui.post(()->{
            if(active!=job || job.cancelled) return;
            activity.send("speechEvent("+job.id+",'"+type+"',"+JSONObject.quote(text)+","+value+")");
            if(type.equals("done") || type.equals("error") || type.equals("idle")) active=null;
        });
    }

    private void run(Job job) {
        ui.removeCallbacks(release);
        job.recording=true;
        worker.execute(()->{
            try {
                job.check();
                Segments segments=new Segments(job);
                record(job,segments);
                job.check();
                segments.flush();
                String result=segments.text.toString().trim();
                if(result.isEmpty()) event(job,"error","没有识别到语音，请靠近麦克风重试",0);
                else event(job,"done",result,0);
            } catch(CancellationException ignored) {
            } catch(IllegalArgumentException e) {
                event(job,"error","无法读取录音",0);
            } catch(Exception | LinkageError | OutOfMemoryError e) {
                event(job,"error",job.recording?"无法使用麦克风，请检查权限和录音设备":"转写失败，请检查文件格式和可用内存",0);
            } finally {
                job.recording=false;
                ui.post(()->{
                    if(!worker.isShutdown()) {
                        ui.removeCallbacks(release);
                        ui.postDelayed(release,60000);
                    }
                });
            }
        });
    }

    private void record(Job job,Segments segments) throws Exception {
        // Decode completed chunks off the microphone thread. Only stop commits the draft.
        BlockingQueue<short[]> frames=new ArrayBlockingQueue<>(320);
        FutureTask<Void> reader=new FutureTask<>(()->{
            capture(job,frames);
            return null;
        });
        Thread thread=new Thread(reader,"dictation-input");
        thread.start();
        try {
            while(!reader.isDone() || !frames.isEmpty()) {
                job.check();
                short[] frame=frames.poll(150,TimeUnit.MILLISECONDS);
                if(frame!=null) segments.accept(frame,frame.length);
            }
            reader.get();
        } finally {
            job.stop=true;
            thread.join(1000);
        }
        job.recording=false;
        job.check();
        event(job,"working","正在转写",0);
    }

    private void capture(Job job,BlockingQueue<short[]> frames) throws Exception {
        int min=AudioRecord.getMinBufferSize(RATE,AudioFormat.CHANNEL_IN_MONO,AudioFormat.ENCODING_PCM_16BIT);
        if(min<=0) throw new IOException();
        String session=MeetingService.captureState!=null?MeetingService.current:null;
        BlockingQueue<short[]> tap=session==null?null:new ArrayBlockingQueue<>(8);
        AudioRecord mic=null;
        short[] samples=new short[2048];
        long count=0;
        try {
            job.check();
            if(tap==null) {
                mic=new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION,RATE,
                    AudioFormat.CHANNEL_IN_MONO,AudioFormat.ENCODING_PCM_16BIT,Math.max(min*2,8192));
                mic.startRecording();
                if(mic.getRecordingState()!=AudioRecord.RECORDSTATE_RECORDING) throw new IOException();
            } else MeetingService.dictation=tap;
            while(!job.stop) {
                job.check();
                int n;
                if(tap!=null) {
                    if(!session.equals(MeetingService.current)) throw new IOException();
                    short[] frame=tap.poll(500,TimeUnit.MILLISECONDS);
                    if(frame==null) { if(job.stop) break; throw new IOException(); }
                    n=frame.length;
                    samples=frame;
                } else n=mic.read(samples,0,1280);
                if(n<=0 || !frames.offer(Arrays.copyOf(samples,n))) throw new IOException();
                count+=n;
                event(job,"recording",Long.toString(count/RATE),LiveInput.level(samples,n));
            }
        } finally {
            if(tap!=null && MeetingService.dictation==tap) MeetingService.dictation=null;
            if(mic!=null) mic.release();
        }
    }

    private void load() {
        if(model!=null) return;
        OfflineRecognizerConfig cfg=new OfflineRecognizerConfig();
        OfflineModelConfig m=cfg.getModelConfig();
        String path=Models.path(activity,false);
        m.getSenseVoice().setModel(path+"model.int8.onnx");
        m.getSenseVoice().setLanguage("auto");
        m.getSenseVoice().setUseInverseTextNormalization(true);
        m.setTokens(path+"tokens.txt");
        m.setNumThreads(2);
        model=new OfflineRecognizer(path.startsWith("/")?null:activity.getAssets(),cfg);
    }

    // Bound memory independently of recording length. Prefer breaks in quiet audio.
    private final class Segments {
        final Job job;
        final StringBuilder text=new StringBuilder();
        final float[] buffer=new float[RATE*22];
        int used,quiet;
        float peak;
        Segments(Job job) { this.job=job; }

        void accept(short[] samples,int count) throws IOException {
            for(int i=0;i<count;i++) {
                float value=samples[i]/32768f;
                buffer[used++]=value;
                peak=Math.max(peak,Math.abs(value));
                quiet=Math.abs(value)<.009f ? quiet+1 : 0;
                if(used==buffer.length || (used>=RATE*10 && quiet>RATE/3)) flush();
            }
        }

        // Reject a sustained test tone or constant level before running ASR.
        boolean varyingEnergy() {
            double min=Double.MAX_VALUE,max=0;
            int voiced=0;
            for(int i=0;i+320<=used;i+=320) {
                double power=0;
                for(int j=i;j<i+320;j++) power+=buffer[j]*buffer[j];
                if(power>0.002) voiced++;
                min=Math.min(min,power);
                max=Math.max(max,power);
            }
            return voiced>=4 && max>min*2;
        }

        void flush() throws IOException {
            job.check();
            if(used>=RATE/4 && peak>.003f && varyingEnergy()) {
                load();
                job.check();
                OfflineStream stream=model.createStream();
                try {
                    stream.acceptWaveform(Arrays.copyOf(buffer,used),RATE);
                    model.decode(stream);
                    String line=model.getResult(stream).getText().trim();
                    if(!line.isEmpty()) {
                        if(text.length()>0) text.append('\n');
                        text.append(line);
                    }
                } finally { stream.release(); }
            }
            used=quiet=0;
            peak=0;
        }
    }

}
