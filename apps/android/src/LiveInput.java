package com.heterokb.mobile;

import android.media.AudioRecord;
import android.media.AudioRecordingConfiguration;
import org.json.JSONObject;
import org.json.JSONException;
import static com.heterokb.mobile.Relay.obj;

/** Counters only. No discarded text or samples in the session summary. */
final class LiveInput {
    final String session;
    JSONObject options;
    volatile boolean selective,silenced,detecting;
    volatile int level,windows,completed,decoded,filtered,duplicates;
    volatile long signalAt;
    private long nextCheck;

    LiveInput(String session,boolean selective) {
        this.session=session;
        this.selective=selective;
    }

    static int level(short[] samples,int n) {
        double sum=0;
        for(int i=0;i<n;i++) sum+=(double)samples[i]*samples[i];
        double rms=Math.sqrt(sum/n);
        return (int)Math.min(100,Math.max(0,36*Math.log10(Math.max(1,rms/5))));
    }

    void observe(AudioRecord mic,short[] samples,int n,long ms) {
        level=level(samples,n);
        if(level>=13) signalAt=Math.max(1,ms);
        if(ms>=nextCheck) {
            nextCheck=ms+2000;
            try {
                AudioRecordingConfiguration config=mic.getActiveRecordingConfiguration();
                silenced=config!=null && config.isClientSilenced();
            } catch(RuntimeException ignored) { /* Some devices expose no recording configuration. */ }
        }
    }

    void restore(JSONObject snapshot) {
        decoded=snapshot.optInt("decoded");
        filtered=snapshot.optInt("filtered");
        duplicates=snapshot.optInt("duplicates");
    }

    JSONObject snapshot() throws JSONException {
        return obj("options",options,"selective",selective,"silenced",silenced,"detecting",detecting,
            "signalAt",signalAt,"windows",windows,"completed",completed,"decoded",decoded,
            "filtered",filtered,"duplicates",duplicates);
    }
}
