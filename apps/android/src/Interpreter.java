package com.heterokb.mobile;

import android.content.Context;
import android.content.res.AssetManager;
import com.k2fsa.sherpa.onnx.*;
import java.util.*;

/** Confined to the inference worker. Speaker prototypes are never persisted. */
final class Interpreter implements AutoCloseable {
    interface Output {
        void line(long start,long end,String text,String lang,int speaker,float[] audio,String alt) throws Exception;
    }
    private final AssetManager assets;
    private final Output output;
    private final String path;
    private final boolean conference,review,dialogue;
    private final float[][] sums=new float[25][];
    private final boolean[][] separate=new boolean[25][25];
    private final int[] counts=new int[25];
    private OfflineRecognizer asr;
    private SpeakerEmbeddingExtractor speaker;
    // Only the latest live session can reuse its speaker centres in this process.
    // No voiceprints in SQLite or exported records.
    private static String recentSession;
    private static List<float[]> recentCenters;
    static synchronized void forget(String id) {
        if(id==null || id.equals(recentSession)) { recentSession=null; recentCenters=null; }
    }
    private final List<float[]> centers=new ArrayList<>();
    private final boolean live;
    private float[] pending;
    private long pendingAt;
    private final int[] weights=new int[24];
    private int previous;
    private long previousEnd=-1;

    Interpreter(Context context,Output output,boolean conference,boolean review,boolean dialogue,String session) {
        live=session!=null;
        if(live) synchronized(Interpreter.class) {
            if(session.equals(recentSession)) {
                centers.addAll(recentCenters);
                Arrays.fill(weights,1);
            }
            recentCenters=centers;
            recentSession=session;
        }
        this.review=review;
        this.dialogue=dialogue;
        path=Models.path(context,conference);
        this.conference=conference;
        this.assets=context.getAssets();
        this.output=output;
    }

    private float[] vector(float[] samples) {
        if(samples.length<12800) return null;
        if(speaker==null) speaker=new SpeakerEmbeddingExtractor(assets,
            new SpeakerEmbeddingExtractorConfig("speech/speaker.onnx",1,false,"cpu"));
        OnlineStream stream=speaker.createStream();
        try {
            stream.acceptWaveform(samples,16000);
            stream.inputFinished();
            if(!speaker.isReady(stream)) return null;
            float[] v=speaker.compute(stream);
            normalize(v);
            return v;
        } finally { stream.release(); }
    }

    private static double dot(float[] a,float[] b) {
        double sum=0;
        for(int i=0;i<a.length;i++) sum+=a[i]*b[i];
        return sum;
    }

    private static void normalize(float[] a) {
        double norm=Math.sqrt(Math.max(1e-12,dot(a,a)));
        for(int i=0;i<a.length;i++) a[i]/=norm;
    }

    private int assign(float[] v,long start,int length) {
        if(v==null) return start-previousEnd<1800 ? previous : 0;
        int best=-1;
        double score=-1;
        for(int i=0;i<centers.size();i++) {
            double similarity=dot(centers.get(i),v);
            if(similarity>score) { score=similarity; best=i; }
        }
        // Short interjections are unreliable enrollment material.
        if(length<25600 && score<.54) return start-previousEnd<1400 ? previous : 0;
        // Remote microphones imprint the room on every voice. Require
        // stronger evidence to link two long turns across a pause.
        double threshold=length<48000 ? .55 : .665;
        if(length<64000 && best+1==previous && start-previousEnd<700) threshold-=.08;
        if(live && best>=0) {
            // Handheld speech varies with distance and orientation. A lone
            // weak turn should not create a third permanent identity.
            threshold=Math.min(threshold,length<48000?.48:.53);
            if(centers.size()>=2 && score<threshold) {
                boolean repeat=pending!=null && start-pendingAt<45000 && dot(pending,v)>.56;
                if(!repeat) {
                    if(length>=30000 && score<.42) {pending=v;pendingAt=start;}
                    return score>=.37?best+1:0;
                }
                pending=null;
            }
        }
        if(score<threshold) {
            if(centers.size()>=weights.length) return 0;
            best=centers.size();
            centers.add(v);
            weights[best]=1;
        } else if(score>.66 && length>=25600) {
            float[] center=centers.get(best);
            for(int i=0;i<v.length;i++) center[i]=center[i]*weights[best]+v[i];
            normalize(center);
            weights[best]=Math.min(12,weights[best]+1);
        }
        return best+1;
    }

    // Verify a plausible turn boundary acoustically before shortening ASR context.
    private int speakerChange(float[] audio) {
        final int step=640, window=40*step;
        if(audio.length<2*window) return -1;
        int n=audio.length/step;
        double[] energy=new double[n+1];
        for(int i=0;i<n;i++) {
            double p=0;
            for(int j=i*step;j<(i+1)*step;j++) p+=audio[j]*audio[j];
            energy[i+1]=energy[i]+p;
        }
        double best=.14;
        int cut=-1;
        for(int i=40;i<n-40;i++) {
            double side=Math.min(energy[i-3]-energy[i-40],energy[i+40]-energy[i+3]);
            double ratio=(energy[i+3]-energy[i-3])*37/(6*side+1e-9);
            if(side>.001 && ratio<best) {cut=i*step;best=ratio;}
        }
        if(cut<0) return -1;
        float[] a=vector(Arrays.copyOfRange(audio,Math.max(0,cut-64000),cut));
        float[] b=vector(Arrays.copyOfRange(audio,cut,Math.min(audio.length,cut+64000)));
        double change=a==null || b==null ? 1 : dot(a,b);
        if(change<.46) return cut;
        // A deeper mid-sentence pause can obscure a turn near either end.
        // Compare the outer voices before searching for a second boundary.
        if(n<275) return change<.54 ? cut : -1;
        a=vector(Arrays.copyOf(audio,56000));
        b=vector(Arrays.copyOfRange(audio,audio.length-56000,audio.length));
        if(a==null || b==null || dot(a,b)>.48) return change<.54 ? cut : -1;
        // Bisect by affinity to the voices at each end. Bound the number
        // of extra embedding calls, even on a very noisy recording.
        int low=40,high=n-40;
        while(high-low>22) {
            int mid=(low+high)/2;
            float[] v=vector(Arrays.copyOfRange(audio,(mid-40)*step,(mid+40)*step));
            if(v==null) return -1;
            if(dot(a,v)>dot(b,v)) low=mid;
            else high=mid;
        }
        int point=(low+high)/2;
        if(Math.abs(point-cut/step)<32) return cut;
        int original=cut;
        best=Double.MAX_VALUE;
        for(int i=point-14;i<=point+14;i++) {
            double p=energy[i+2]-energy[i-2];
            if(p<best) {cut=i*step;best=p;}
        }
        // A gradual drift can bias the bisection. Require an actual
        // contrast at the proposed alternative before moving the boundary.
        a=vector(Arrays.copyOfRange(audio,Math.max(0,cut-64000),cut));
        b=vector(Arrays.copyOfRange(audio,cut,Math.min(audio.length,cut+64000)));
        if(a==null || b==null || dot(a,b)>=Math.min(change,.54)) return change<.54 ? original : -1;
        return cut;
    }

    void recognize(long start,float[] samples) throws Exception {
        if(conference) {
            int cut=speakerChange(samples);
            if(cut>0) {
                decode(start,Arrays.copyOf(samples,cut));
                decode(start+cut/16,Arrays.copyOfRange(samples,cut,samples.length));
                return;
            }
        }
        decode(start,samples);
    }

    private OfflineRecognizerResult hear(float[] data) {
        OfflineStream stream=asr.createStream();
        try {
            stream.acceptWaveform(data,16000);
            asr.decode(stream);
            return asr.getResult(stream);
        } finally { stream.release(); }
    }

    private static float[] emphasize(float[] x) {
        float[] y=new float[x.length-1];
        for(int i=0;i<y.length;i++) y[i]=x[i+1]-.93f*x[i];
        return y;
    }

    // Revisit prototypes only after hearing the entire file.
    int[] regroup() {
        int[] map=new int[25];
        for(int i=1;i<map.length;i++) map[i]=i;
        if(dialogue) {
            // Compare the whole groups, including short turns that do not
            // update the live prototypes. Keep distinct turns apart and
            // accept only mutually best pairs, never chains of merges.
            int[] nearest=new int[25];
            for(int i=1;i<=centers.size();i++) normalize(sums[i]);
            for(int i=1;i<=centers.size();i++) {
                double best=-1,next=-1;
                for(int j=1;j<=centers.size();j++) if(i!=j) {
                    double v=dot(sums[i],sums[j]);
                    if(v>best) { next=best; best=v; nearest[i]=j; }
                    else next=Math.max(next,v);
                }
                int j=nearest[i];
                // A forced split can put one speaker on both sides of a cut.
                // Overrule that constraint only for well-supported centroids.
                boolean repeated=counts[i]>=3 && counts[j]>=3 && best>.82;
                if((separate[i][j] && !repeated) || best-next<.10 ||
                    best<(counts[i]==1 && counts[j]==1 ? .64 : .75)) nearest[i]=0;
            }
            for(int i=1;i<=centers.size();i++) {
                int j=nearest[i];
                if(j>i && nearest[j]==i) map[j]=i;
            }
            return map;
        }
        for(int i=1;i<=centers.size();i++) {
            if(counts[i]!=1) continue; // Repeat appearances are independent evidence of identity.
            int best=i;
            double score=-1,next=-1;
            for(int j=1;j<=centers.size();j++) {
                if(counts[j]<=3 || separate[i][j]) continue;
                double v=dot(centers.get(i-1),centers.get(j-1));
                if(v>score) { next=score; score=v; best=j; }
                else next=Math.max(next,v);
            }
            if(score>.63 && score-next>.08) {
                map[i]=best;
                for(int k=1;k<25;k++) if(separate[i][k]) separate[best][k]=separate[k][best]=true;
            }
        }
        return map;
    }

    private void decode(long start,float[] samples) throws Exception {
        if(asr==null) {
            OfflineRecognizerConfig cfg=new OfflineRecognizerConfig();
            OfflineModelConfig m=cfg.getModelConfig();
            if(conference) {
                m.getTransducer().setEncoder(path+"encoder.int8.onnx");
                m.getTransducer().setDecoder(path+"decoder.int8.onnx");
                m.getTransducer().setJoiner(path+"joiner.int8.onnx");
                m.setTokens(path+"tokens.txt");
                m.setModelType("nemo_transducer");
            } else {
                m.getSenseVoice().setModel(path+"model.int8.onnx");
                m.getSenseVoice().setLanguage("auto");
                m.getSenseVoice().setUseInverseTextNormalization(true);
                m.setTokens(path+"tokens.txt");
            }
            m.setNumThreads(2);
            asr=new OfflineRecognizer(path.startsWith("/")?null:assets,cfg);
        }
        OfflineRecognizerResult r=hear(conference?emphasize(samples):samples);
        String text=r.getText().trim();
        if(text.isEmpty() || !text.matches("(?s).*[\\p{L}\\p{N}].*")) return;
        String lang=conference?"en":r.getLang().replaceAll("[^a-zA-Z-]","");
        int last=previous;
        float[] signature=vector(samples);
        previous=assign(signature,start,samples.length);
        if(dialogue && previous>0 && signature!=null) {
            if(sums[previous]==null) sums[previous]=new float[signature.length];
            float weight=(float)Math.sqrt(Math.min(96000,samples.length)/16000.0);
            for(int i=0;i<signature.length;i++) sums[previous][i]+=signature[i]*weight;
        }
        counts[previous]++;
        if(last>0 && previous>0 && last!=previous && start-previousEnd<=200)
            separate[last][previous]=separate[previous][last]=true;
        previousEnd=start+samples.length/16;
        String alternate=text;
        if(review && samples.length>=16000) {
            // Stability test with a small speed perturbation, no additional model in RAM.
            float[] alt=new float[(samples.length-1)*20/21];
            for(int i=0;i<alt.length;i++) {
                int k=i*21/20;
                alt[i]=samples[k]+(samples[k+1]-samples[k])*(i%20)*.05f;
            }
            alternate=hear(alt).getText().trim();
        }
        output.line(start,previousEnd,text,lang,previous,samples,alternate);
    }

    public void close() {
        if(speaker!=null) { speaker.release(); speaker=null; }
        if(asr!=null) { asr.release(); asr=null; }
    }
}

