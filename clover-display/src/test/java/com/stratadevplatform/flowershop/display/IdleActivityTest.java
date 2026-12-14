package com.stratadevplatform.flowershop.display;

import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.drawable.ColorDrawable;
import android.util.Base64;
import android.view.ViewGroup;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;
import com.clover.sdk.cfp.activity.CFPConstants;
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

@RunWith(RobolectricTestRunner.class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = {27, 29}, qualifiers = "w1280dp-h800dp-land-mdpi")
public class IdleActivityTest {
    private ActivityController<IdleActivity> launch(String payload) {
        Intent intent = new Intent("com.stratadevplatform.flowershop.display.IDLE")
                .putExtra(CFPConstants.EXTRA_PAYLOAD, payload);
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
}
