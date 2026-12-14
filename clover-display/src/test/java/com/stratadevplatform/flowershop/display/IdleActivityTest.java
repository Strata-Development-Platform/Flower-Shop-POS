package com.stratadevplatform.flowershop.display;

import android.content.Intent;
import android.os.Looper;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.drawable.ColorDrawable;
import android.util.Base64;
import android.view.ViewGroup;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;
import com.clover.sdk.cfp.activity.CFPConstants;
import com.clover.sdk.cfp.activity.helper.CloverCFPActivityHelper;
import java.io.ByteArrayOutputStream;
import org.json.JSONObject;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.Robolectric;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.annotation.Config;
import org.robolectric.annotation.GraphicsMode;
import org.robolectric.android.controller.ActivityController;

import static org.junit.Assert.*;
import static org.robolectric.Shadows.shadowOf;

@RunWith(RobolectricTestRunner.class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = {27, 29}, qualifiers = "w1280dp-h800dp-land-mdpi")
public class IdleActivityTest {
    private ActivityController<IdleActivity> launch(String payload) {
        Intent intent = new Intent("com.stratadevplatform.flowershop.display.IDLE")
                .putExtra(CFPConstants.EXTRA_PAYLOAD, payload)
                .putExtra(CloverCFPActivityHelper.EXTRA_ACTIVITY_REQCODE, 41);
        return Robolectric.buildActivity(IdleActivity.class, intent).setup();
    }

    private LinearLayout layout(IdleActivity activity) {
        ViewGroup root = activity.findViewById(android.R.id.content);
        return (LinearLayout) root.getChildAt(0);
    }

    @Test public void showsOnlyShopLogoAndName() throws Exception {
        Bitmap logo = Bitmap.createBitmap(320, 100, Bitmap.Config.ARGB_8888);
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        logo.compress(Bitmap.CompressFormat.WEBP, 90, bytes);
        String name = "The Corner Flower Shop";
        String payload = new JSONObject().put("name", name)
                .put("logo", Base64.encodeToString(bytes.toByteArray(), Base64.NO_WRAP)).toString();
        try (ActivityController<IdleActivity> controller = launch(payload)) {
            LinearLayout root = layout(controller.get());
            assertEquals(Color.WHITE, ((ColorDrawable) root.getBackground()).getColor());
            assertEquals(2, root.getChildCount());
            ImageView image = (ImageView) root.getChildAt(0);
            assertEquals(ImageView.ScaleType.FIT_CENTER, image.getScaleType());
            assertNotNull(image.getDrawable());
            TextView title = (TextView) root.getChildAt(1);
            assertEquals(name, title.getText().toString());
            assertTrue(image.getBottom() < title.getTop());
            assertTrue(title.getBottom() <= root.getHeight());
        }
    }

    @Test public void missingLogoAndLongNameStayOnScreen() {
        String name = "The Corner Flower Shop and Botanical Garden at Lakeside Square";
        try (ActivityController<IdleActivity> controller = launch("{\"name\":\"" + name + "\"}")) {
            LinearLayout root = layout(controller.get());
            assertEquals(1, root.getChildCount());
            TextView title = (TextView) root.getChildAt(0);
            assertEquals(name, title.getText().toString());
            assertTrue(title.getWidth() > 0);
            assertTrue(title.getBottom() <= root.getHeight());
        }
    }

    @Test public void invalidImageFallsBackToNameOnly() {
        try (ActivityController<IdleActivity> controller = launch("{\"name\":\"Fern\",\"logo\":\"#\"}")) {
            assertEquals(1, layout(controller.get()).getChildCount());
        }
    }

    @Test public void invalidBrandingExits() {
        try (ActivityController<IdleActivity> controller = launch("{}")) {
            assertTrue(controller.get().isFinishing());
        }
    }

    private void checkLayout(int width, int height) throws Exception {
        for (int[] dimensions : new int[][]{{360, 360}, {600, 120}, {140, 320}}) {
            Bitmap logo = Bitmap.createBitmap(dimensions[0], dimensions[1], Bitmap.Config.ARGB_8888);
            logo.eraseColor(Color.rgb(75, 119, 85));
            ByteArrayOutputStream buffer = new ByteArrayOutputStream();
            assertTrue(logo.compress(Bitmap.CompressFormat.WEBP, 90, buffer));
            String name = dimensions[0] == 360 ? "King William Florist" :
                    "Rose & Fern Florist — Flowers, Gifts and Botanical Gardens at Lakeside Square";
            String payload = new JSONObject().put("name", name)
                    .put("logo", Base64.encodeToString(buffer.toByteArray(), Base64.NO_WRAP)).toString();
            try (ActivityController<IdleActivity> controller = launch(payload)) {
                IdleActivity screen = controller.get();
                LinearLayout root = layout(screen);
                assertEquals(width, root.getWidth(), 2);
                assertEquals(height, root.getHeight(), 2);
                assertEquals(2, root.getChildCount());
                ImageView image = (ImageView) root.getChildAt(0);
                TextView title = (TextView) root.getChildAt(1);
                assertEquals(name, title.getText().toString());
                assertTrue(image.getTop() > 0 && image.getBottom() < title.getTop());
                assertTrue(title.getBottom() < root.getHeight());
                assertEquals(root.getHeight() - title.getBottom(), image.getTop(), 2);
                assertEquals(root.getWidth(), image.getLeft() + image.getRight(), 2);
                assertEquals(root.getWidth(), title.getLeft() + title.getRight(), 2);
                assertEquals((float) dimensions[0] / dimensions[1],
                        (float) image.getWidth() / image.getHeight(), .04);
                for (int i = 0; i < title.getLineCount(); i++) {
                    assertEquals(0, title.getLayout().getEllipsisCount(i));
                    assertTrue(title.getLayout().getLineWidth(i) <= title.getWidth() + 1);
                }
                // Ignore a previous session, then yield to the current Pay Display session.
                String finish = "com.clover.cfp.activity.FINISH";
                String key = CloverCFPActivityHelper.EXTRA_ACTIVITY_REQCODE;
                screen.sendBroadcast(new Intent(finish).putExtra(key, 40));
                shadowOf(Looper.getMainLooper()).idleFor(java.time.Duration.ofSeconds(1));
                assertFalse(screen.isFinishing());
                screen.sendBroadcast(new Intent(finish).putExtra(key, 41));
                shadowOf(Looper.getMainLooper()).idleFor(java.time.Duration.ofSeconds(1));
                assertTrue(screen.isFinishing());
            }
        }
    }

    @Test @Config(sdk = {27, 29}, qualifiers = "w360dp-h640dp-port-xhdpi")
    public void flexSecondGeneration() throws Exception { checkLayout(720, 1280); }

    @Test @Config(sdk = {29}, qualifiers = "w360dp-h720dp-port-xhdpi")
    public void flexThirdGeneration() throws Exception { checkLayout(720, 1440); }

    @Test @Config(sdk = {33, 35}, qualifiers = "w360dp-h720dp-port-xhdpi")
    public void flexFourthGenerationAndPocket() throws Exception { checkLayout(720, 1440); }

    @Test @Config(sdk = {27, 29}, qualifiers = "w962dp-h601dp-land-tvdpi")
    public void miniSecondAndThirdGeneration() throws Exception { checkLayout(1280, 800); }

    // Broader landscape coverage without assuming a specific fourth generation panel or OS.
    @Test @Config(sdk = {33, 35}, qualifiers = "w1280dp-h800dp-land-mdpi")
    public void newerLandscape() throws Exception { checkLayout(1280, 800); }

    @Test @Config(sdk = {34, 35}, qualifiers = "w960dp-h540dp-land-xhdpi")
    public void widerLandscape() throws Exception { checkLayout(1920, 1080); }
}
