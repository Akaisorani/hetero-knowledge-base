package com.heterokb.mobile;

import android.app.job.*;

public final class PhoneJob extends JobService {
    private volatile Runnable current;
    @Override public boolean onStartJob(JobParameters params) {
        current=new Runnable() {
            public void run() {
                if(current==this) jobFinished(params,false);
            }
        };
        try { return PhoneStore.get(this).start(current); }
        catch(Exception e) { return false; }
    }
    @Override public boolean onStopJob(JobParameters params) {
        Runnable stopped=current;
        current=null;
        if(stopped!=null) PhoneStore.get(this).stopped(stopped);
        return false; // The periodic schedule remains active.
    }
}
