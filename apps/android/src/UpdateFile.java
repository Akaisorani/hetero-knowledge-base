package com.heterokb.mobile;

import android.content.*;
import android.database.*;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;
import java.io.*;

/** Only the verified installer is readable, and only through a temporary URI grant. */
public final class UpdateFile extends ContentProvider {
    static File apk(Context c) { return new File(c.getCacheDir(),"update.apk"); }
    static Uri uri(Context c) { return Uri.parse("content://"+c.getPackageName()+".update/update.apk"); }
    @Override public boolean onCreate() { return true; }
    @Override public String getType(Uri u) { return "application/vnd.android.package-archive"; }
    @Override public ParcelFileDescriptor openFile(Uri u,String mode) throws FileNotFoundException {
        if(!u.equals(uri(getContext())) || !"r".equals(mode)) throw new FileNotFoundException();
        return ParcelFileDescriptor.open(apk(getContext()),ParcelFileDescriptor.MODE_READ_ONLY);
    }
    @Override public Cursor query(Uri u,String[] projection,String where,String[] args,String order) {
        if(!u.equals(uri(getContext()))) return null;
        MatrixCursor c=new MatrixCursor(new String[]{OpenableColumns.DISPLAY_NAME,OpenableColumns.SIZE});
        c.addRow(new Object[]{"HeteroKB.apk",apk(getContext()).length()});
        return c;
    }
    @Override public Uri insert(Uri u,ContentValues values) { throw new UnsupportedOperationException(); }
    @Override public int update(Uri u,ContentValues v,String w,String[] a) { throw new UnsupportedOperationException(); }
    @Override public int delete(Uri u,String w,String[] a) { throw new UnsupportedOperationException(); }
}
