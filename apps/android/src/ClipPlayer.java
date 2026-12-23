package com.heterokb.mobile;

import android.media.*;
import android.net.Uri;
import android.os.*;

/** One foreground preview. No audio copy, URI database or persistent grant. */
final class ClipPlayer {
    private final Main activity;
    private final Handler ui=new Handler(Looper.getMainLooper());
    private MediaPlayer player;
    private AudioFocusRequest focus;
    private String session;
    private Uri source;
    private int token;
    private final Runnable finish=()->stop(false);

    ClipPlayer(Main activity) { this.activity=activity; }

    void bind(String id,Uri uri) {
        stop(false);
        session=id;
        source=uri;
    }

    boolean matches(String id) { return source!=null && id.equals(session); }

    void play(int serial,long start,long end) {
        stop(false);
        token=serial;
        if(source==null || start<0 || end<=start || end-start>32000 || !activity.hasWindowFocus()) {
            notifyState("error");
            return;
        }
        MediaPlayer p=new MediaPlayer();
        player=p;
        try {
            AudioAttributes attrs=new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build();
            p.setAudioAttributes(attrs);
            p.setOnErrorListener((mp,what,extra)->{
                if(mp==player) stop(true);
                return true;
            });
            p.setOnCompletionListener(mp->{ if(mp==player) stop(false); });
            p.setOnPreparedListener(mp->{
                if(mp!=player) return;
                if(mp.getDuration()>0 && mp.getDuration()<=start) {stop(true);return;}
                mp.seekTo(start,MediaPlayer.SEEK_CLOSEST);
            });
            p.setOnSeekCompleteListener(mp->{
                if(mp!=player) return;
                if(!activity.hasWindowFocus()) {stop(false);return;}
                focus=new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
                    .setAudioAttributes(attrs).setOnAudioFocusChangeListener(change->{
                        if(change<0 && mp==player) stop(false);
                    },ui).build();
                if(activity.getSystemService(AudioManager.class).requestAudioFocus(focus)
                        !=AudioManager.AUDIOFOCUS_REQUEST_GRANTED) {stop(true);return;}
                mp.start();
                notifyState("playing");
                ui.removeCallbacks(finish);
                ui.postDelayed(finish,end-start);
            });
            p.setDataSource(activity,source);
            p.prepareAsync();
            ui.postDelayed(finish,15000);
        } catch(Exception e) { stop(true); }
    }

    private void notifyState(String state) {
        activity.send("clipState("+token+",'"+state+"')");
    }

    void stop(boolean error) {
        if(player==null) return;
        ui.removeCallbacks(finish);
        MediaPlayer old=player;
        player=null;
        old.release();
        if(focus!=null) activity.getSystemService(AudioManager.class).abandonAudioFocusRequest(focus);
        focus=null;
        notifyState(error?"error":"idle");
    }
}
