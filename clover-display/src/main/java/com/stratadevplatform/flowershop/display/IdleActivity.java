package com.stratadevplatform.flowershop.display;

import android.app.Activity;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Bundle;
import android.text.TextUtils;
import android.util.Base64;
import android.util.DisplayMetrics;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.ViewGroup.LayoutParams;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;
import com.clover.sdk.cfp.activity.helper.CloverCFPActivityHelper;
import org.json.JSONException;
import org.json.JSONObject;

/** A non-blocking Clover customer-facing activity. No network, storage or payment access. */
public final class IdleActivity extends Activity {
    private CloverCFPActivityHelper clover;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        if (!"com.stratadevplatform.flowershop.display.IDLE".equals(getIntent().getAction())) {
            finish();
            return;
        }
        clover = new CloverCFPActivityHelper(this);
        String payload = clover.getInitialPayload();
        if (payload == null || payload.length() > 36000) {
            finish();
            return;
        }
        try {
            JSONObject brand = new JSONObject(payload);
            String name = brand.getString("name").trim();
            if (name.isEmpty() || name.length() > 240) {
                finish();
                return;
            }
            showBrand(name, decodeLogo(brand.optString("logo")));
        } catch (JSONException e) {
            finish();
        }
    }

    private static Bitmap decodeLogo(String encoded) {
        if (encoded.isEmpty() || encoded.length() > 32768) return null;
        try {
            byte[] data = Base64.decode(encoded, Base64.DEFAULT);
            if (data.length < 20 || data[0] != 'R' || data[1] != 'I' || data[2] != 'F' || data[3] != 'F'
                    || data[8] != 'W' || data[9] != 'E' || data[10] != 'B' || data[11] != 'P') return null;
            BitmapFactory.Options options = new BitmapFactory.Options();
            options.inJustDecodeBounds = true;
            BitmapFactory.decodeByteArray(data, 0, data.length, options);
            if (options.outWidth < 1 || options.outHeight < 1 ||
                    options.outWidth > 600 || options.outHeight > 360) return null;
            return BitmapFactory.decodeByteArray(data, 0, data.length);
        } catch (IllegalArgumentException e) {
            return null;
        }
    }

    private void showBrand(String name, Bitmap logo) {
        DisplayMetrics screen = getResources().getDisplayMetrics();
        int width = screen.widthPixels, height = screen.heightPixels;
        LinearLayout layout = new LinearLayout(this);
        layout.setBackgroundColor(Color.WHITE);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setGravity(Gravity.CENTER);
        if (logo != null) {
            ImageView image = new ImageView(this);
            image.setImageBitmap(logo);
            image.setScaleType(ImageView.ScaleType.FIT_CENTER);
            LinearLayout.LayoutParams bounds = new LinearLayout.LayoutParams(
                    (int) (width * .64), (int) (height * .43));
            bounds.bottomMargin = (int) (height * .05);
            layout.addView(image, bounds);
        }
        TextView title = new TextView(this);
        title.setGravity(Gravity.CENTER);
        title.setTypeface(Typeface.SERIF);
        title.setTextColor(Color.rgb(29, 54, 45));
        title.setText(name);
        title.setMaxLines(3);
        title.setEllipsize(TextUtils.TruncateAt.END);
        float size = Math.min(height * .077f, width * .084f);
        title.setTextSize(TypedValue.COMPLEX_UNIT_PX, size);
        float measured = title.getPaint().measureText(name);
        if (measured > width * .85f) {
            title.setTextSize(TypedValue.COMPLEX_UNIT_PX, size * Math.max(.62f, width * .85f / measured));
        }
        layout.addView(title, (int) (width * .86), LayoutParams.WRAP_CONTENT);
        setContentView(layout);
    }

    @Override protected void onDestroy() {
        if (clover != null) clover.dispose();
        super.onDestroy();
    }
}
