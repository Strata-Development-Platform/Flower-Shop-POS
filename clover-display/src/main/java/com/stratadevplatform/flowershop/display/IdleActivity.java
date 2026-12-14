package com.stratadevplatform.flowershop.display;

import android.app.Activity;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Bundle;
import android.text.TextUtils;
import android.util.Base64;
import android.text.StaticLayout;
import android.text.TextPaint;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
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
        setContentView(new BrandLayout(name, logo));
    }

    /** Measure the actual window on each resize, including portrait Flex and landscape Mini. */
    private final class BrandLayout extends LinearLayout {
        private final TextView title;
        private final Bitmap logo;
        private final ImageView image;
        private int lastWidth, lastHeight;

        BrandLayout(String name, Bitmap logo) {
            super(IdleActivity.this);
            this.logo = logo;
            setBackgroundColor(Color.WHITE);
            setOrientation(VERTICAL);
            setGravity(Gravity.CENTER);
            image = logo == null ? null : new ImageView(getContext());
            if (image != null) {
                image.setImageBitmap(logo);
                image.setScaleType(ImageView.ScaleType.FIT_CENTER);
                addView(image, new LayoutParams(0, 0));
            }
            title = new TextView(getContext());
            title.setGravity(Gravity.CENTER);
            title.setTypeface(Typeface.SERIF);
            title.setTextColor(Color.rgb(29, 54, 45));
            title.setText(name);
            title.setMaxLines(5);
            title.setEllipsize(TextUtils.TruncateAt.END);
            if (android.os.Build.VERSION.SDK_INT >= 29) {
                title.setBreakStrategy(android.graphics.text.LineBreaker.BREAK_STRATEGY_BALANCED);
            }
            title.setHyphenationFrequency(android.text.Layout.HYPHENATION_FREQUENCY_NONE);
            addView(title, new LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT));
        }

        @Override protected void onMeasure(int widthSpec, int heightSpec) {
            int width = View.MeasureSpec.getSize(widthSpec);
            int height = View.MeasureSpec.getSize(heightSpec);
            if (width > 0 && height > 0 && (width != lastWidth || height != lastHeight)) {
                lastWidth = width;
                lastHeight = height;
                boolean portrait = height > width;
                int shorter = Math.min(width, height);
                if (image != null) {
                    float scale = Math.min(width * (portrait ? .74f : .64f) / logo.getWidth(),
                            height * (portrait ? .36f : .43f) / logo.getHeight());
                    LayoutParams bounds = (LayoutParams) image.getLayoutParams();
                    bounds.width = Math.max(1, Math.round(logo.getWidth() * scale));
                    bounds.height = Math.max(1, Math.round(logo.getHeight() * scale));
                    bounds.bottomMargin = Math.round(shorter * (portrait ? .072f : .05f));
                }
                int available = Math.max(1, Math.round(width * .86f));
                title.getLayoutParams().width = available;
                float maximum = shorter * .077f;
                title.setTextSize(TypedValue.COMPLEX_UNIT_PX,
                        fitName(available, height * .36f, maximum));
            }
            super.onMeasure(widthSpec, heightSpec);
        }

        private float fitName(int width, float maxHeight, float maximum) {
            CharSequence name = title.getText();
            TextPaint paint = new TextPaint(title.getPaint());
            paint.setTextSize(maximum);
            float single = maximum * width / Math.max(1f, paint.measureText(name, 0, name.length()));
            // Keep shorter names on one line. Give longer ones balanced, readable lines.
            if (single >= maximum * .78f) return Math.min(maximum, single * .99f);
            float size = maximum;
            for (int attempt = 0; attempt < 14; attempt++) {
                paint.setTextSize(size);
                StaticLayout text = StaticLayout.Builder.obtain(name, 0, name.length(), paint, width)
                        .setBreakStrategy(title.getBreakStrategy())
                        .setHyphenationFrequency(title.getHyphenationFrequency()).build();
                if (text.getHeight() <= maxHeight && text.getLineCount() <= title.getMaxLines()) {
                    return size;
                }
                size *= .88f;
            }
            return size;
        }
    }

    @Override protected void onDestroy() {
        if (clover != null) clover.dispose();
        super.onDestroy();
    }
}
