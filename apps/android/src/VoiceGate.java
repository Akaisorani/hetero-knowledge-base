package com.heterokb.mobile;

import android.content.res.AssetManager;
import com.k2fsa.sherpa.onnx.*;
import java.util.Arrays;
import java.util.concurrent.CancellationException;

/** 32 ms frames, 256 ms look-back. Raw samples live only in bounded buffers. */
final class VoiceGate implements AutoCloseable {
    interface Sink {
        void speech(long start, float[] samples);
        void tick(long ms,long frames);
    }
    static final int RATE=16000, N=512;
    private final float[] frame=new float[N], pre, phrase;
    private final float[] detection=new float[N];
    private double peak;
    private final int lookback;
    private final boolean conference,dialogue;
    private final Sink sink;
    private final LiveInput input;
    private final Vad vad;
    private int offset, slot, active, votes, tail, count, quiet;
    private long frames, checks, start, previousEnd;
    private boolean reset,weakOnset;

    VoiceGate(AssetManager assets,Sink sink,boolean conference,boolean dialogue,LiveInput input) {
        this.input=input;
        this.dialogue=dialogue;
        this.conference=conference;
        lookback=input!=null ? 14 : dialogue ? 9 : conference ? 352 : 8;
        pre=new float[lookback*N];
        phrase=new float[(conference?704:480)*N];
        this.sink=sink;
        VadModelConfig cfg=new VadModelConfig();
        cfg.getSileroVadModelConfig().setModel("speech/silero.onnx");
        cfg.getSileroVadModelConfig().setWindowSize(N);
        cfg.setNumThreads(1);
        vad=new Vad(assets,cfg);
    }

    void sample(float sample) {
        frame[offset++]=sample;
        if(offset==N) {
            offset=0;
            process();
        }
    }

    private void process() {
        if(Thread.currentThread().isInterrupted()) throw new CancellationException();
        frames++;
        if((frames&31)==0) sink.tick(frames*32,checks);
        double power=0;
        for(float x:frame) power+=x*x;
        // Avoid the neural model during sustained quiet. A hangover lets VAD
        // finish the utterance and preserves low volume endings.
        double floor=N*((input!=null || dialogue) ? .00000025 : .00000225);
        if(power>floor) active=24;
        quiet=power>(input!=null?floor:N*.00000225) ? 0 : Math.min(quiet+1,128);
        float p=0;
        if(active>0 || count>0) {
            active=Math.max(0,active-1);
            if(dialogue || input!=null) {
                // A fast attack and slow release preserve weak distant speech
                // without pumping the signal fed to ASR or speaker matching.
                peak*=.975;
                for(float v:frame) peak=Math.max(peak,Math.abs(v));
                float gain=(float)Math.max(1,Math.min(input!=null?36:12,(input!=null?.55:.88)/Math.max(peak,1e-6)));
                for(int i=0;i<N;i++) detection[i]=frame[i]*gain;
                p=vad.compute(detection);
            } else p=vad.compute(frame);
            checks++;
            reset=true;
        } else if(reset) {
            vad.reset();
            reset=false;
        }
        System.arraycopy(frame,0,pre,slot*N,N);
        slot=(slot+1)%lookback;
        if(count==0) {
            votes=p>((dialogue || input!=null) ? .45f : .52f) ? votes+1 : Math.max(0,votes-1);
            if(votes<(input!=null?3:4)) return;
            if(input!=null) input.detecting=true;
            int n=(int)Math.min(frames-previousEnd,lookback);
            if(conference) {
                // Keep weak initial words, but do not pull a preceding speaker
                // across a long silent lead-in.
                int blank=0;
                for(int j=1;j<=n;j++) {
                    int at=((slot+lookback-j)%lookback)*N;
                    double e=0;
                    for(int k=at;k<at+N;k++) e+=pre[k]*pre[k];
                    blank=e>N*.00000225 ? 0 : blank+1;
                    if(blank==10) { n=j; break; }
                }
            }
            weakOnset=n>64;
            start=(frames-n)*32;
            for(int j=0;j<n;j++)
                System.arraycopy(pre,((slot+lookback-n+j)%lookback)*N,phrase,j*N,N);
            count=n*N;
        } else {
            System.arraycopy(frame,0,phrase,count,N);
            count+=N;
            tail=p<.32f ? tail+1 : 0;
            // Keep a little more context around isolated syllables. Prefer a
            // shorter natural pause to a forced cut in uninterrupted speech.
            int pause=count/N-tail<60 ? 25 : count/N>320 ? 7 : 13;
            if(conference) {
                // A weak VAD score in an echoing room can still contain words.
                // Keep context, with shorter pauses only near the model window.
                pause=quiet>=22 ? 22 : weakOnset ? 78 : count/N>580 ? 9 : count/N>455 ? 18 : 78;
                // Avoid spanning silent gaps and short replies in fast dialogue.
                if(dialogue) pause=count/N-tail<40 ? 13 : 9;
                if(count==phrase.length && (weakOnset ? quiet<8 : tail<5)) {
                    splitAtValley();
                    return;
                }
            }
            // Limit latency in a live conversation without changing file segmentation.
            if(input!=null && (quiet>=20 || count>=N*256)) emit();
            else if(tail>=pause || count==phrase.length) emit();
        }
    }

    private void splitAtValley() {
        int cut=count;
        double best=Double.MAX_VALUE;
        for(int i=count-200*N;i<count-2*N;i+=N) {
            double energy=0;
            for(int j=i-N;j<i+N;j++) energy+=phrase[j]*phrase[j];
            if(energy<best) { best=energy; cut=i; }
        }
        sink.speech(start,Arrays.copyOf(phrase,cut));
        weakOnset=false;
        start+=cut/16;
        previousEnd=start/32;
        count-=cut;
        System.arraycopy(phrase,cut,phrase,0,count);
        tail=0;
    }

    private void emit() {
        if(count>0) {
            int trim=dialogue ? tail-2 : conference ? Math.min(quiet,tail)-10 : tail-4;
            int length=count-Math.max(0,trim)*N;
            if(length>=N*9) {
                previousEnd=start/32+length/N;
                float[] clip=Arrays.copyOf(phrase,length);
                if(input!=null) {
                    float top=0;
                    for(float v:clip) top=Math.max(top,Math.abs(v));
                    if(top>0 && top<.12f) {
                        float gain=Math.min(36,.25f/top);
                        for(int i=0;i<clip.length;i++) clip[i]*=gain;
                    }
                }
                sink.speech(start,clip);
            }
        }
        if(input!=null) input.detecting=false;
        votes=tail=count=0;
    }

    void finish() {
        if(offset!=0) {
            Arrays.fill(frame,offset,N,0);
            process();
        }
        emit();
        sink.tick(frames*32,checks);
    }

    public void close() { vad.release(); }
}

