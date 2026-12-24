package com.heterokb.mobile;

import android.content.*;
import android.database.*;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;
import java.io.*;

/** Temporary grant for one full-resolution system-camera output. */
public final class CameraFile extends ContentProvider {
    static Uri uri(Context c,String token) {
        return Uri.parse("content://"+c.getPackageName()+".camera/"+token);
    }
    static File file(Context c,String token) {
        return new File(c.getCacheDir(),"capture-"+token+".jpg");
    }
    private File resolve(Uri u) throws FileNotFoundException {
        String token=u.getLastPathSegment();
        if(token==null || !token.matches("[0-9a-f-]{36}") || !uri(getContext(),token).equals(u))
            throw new FileNotFoundException();
        File f=file(getContext(),token);
        if(!f.isFile()) throw new FileNotFoundException();
        return f;
    }
    @Override public boolean onCreate() { return true; }
    @Override public String getType(Uri u) { return "image/jpeg"; }
    @Override public ParcelFileDescriptor openFile(Uri u,String mode) throws FileNotFoundException {
        return ParcelFileDescriptor.open(resolve(u),ParcelFileDescriptor.parseMode(mode));
    }
    @Override public Cursor query(Uri u,String[] projection,String where,String[] args,String order) {
        try {
            File f=resolve(u);
            MatrixCursor c=new MatrixCursor(new String[]{OpenableColumns.DISPLAY_NAME,OpenableColumns.SIZE});
            c.addRow(new Object[]{f.getName(),f.length()});
            return c;
        } catch(FileNotFoundException e) { return null; }
    }
    @Override public Uri insert(Uri u,ContentValues values) { throw new UnsupportedOperationException(); }
    @Override public int update(Uri u,ContentValues v,String w,String[] a) { throw new UnsupportedOperationException(); }
    @Override public int delete(Uri u,String w,String[] a) { throw new UnsupportedOperationException(); }
}
