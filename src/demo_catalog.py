"""Bellflower's fictional recipes, occasion collections and published size choices."""

# Photo, Standard price, price step and florist's description. Reuse the same
# design photo across occasions just as a shop does with its seasonal recipes.
RECIPES = {
    "blush": ("house-0", 49, 20, "Pink garden roses and ivory spray roses nestle into soft greens in a clear vase. The short stems keep the blooms close together on a desk or breakfast table."),
    "market": ("house-1", 60, 15, "Sunflowers, pink zinnias and purple stock come wrapped in paper with a peach bow. Snip the stems and spread them out in your favorite pitcher."),
    "lily": ("house-2", 35, 15, "A living peace lily pairs arching green leaves with white blooms in a cream pot. Give it bright, indirect light and check the soil before watering."),
    "ivory": ("house-3", 85, 25, "Ivory roses rise through a cloud of tiny white flowers and soft greens. A sturdy vase makes this an easy piece to set on a welcome table or mantel."),
    "table": ("house-4", 95, 30, "Peach roses sit just above cream hydrangeas with greenery trailing over a footed bowl. A low, all-around design leaves room for conversation across the table."),
    "red": ("romance-0", 89, 35, "Deep red roses open above a collar of fern and glossy salal. Their long stems cross in a clear glass vase for a classic, full silhouette."),
    "coral": ("romance-1", 54, 15, "Coral tulips bend over the rim of a white pitcher. The stems will continue to grow and turn toward the light, changing the shape a little each morning."),
    "violet": ("romance-2", 74, 20, "Purple lisianthus buds mingle with open lavender roses and silver eucalyptus. The textured lilac vase picks up the lighter shades of the petals."),
    "peony": ("romance-3", 115, 35, "Ruffled pink peonies and layers of ranunculus spill over a low brass bowl. A few tight buds give the arrangement room to open over the next few days."),
    "berry": ("romance-4", 65, 20, "Red gerbera daisies, blush spray roses and clusters of hypericum berries fill a red glass cube. Variegated leaves soften the corners."),
    "orchid": ("romance-5", 68, 25, "A white moth orchid carries open blossoms and small buds on a graceful arch above a moss-lined pot. Find it a bright spot away from direct afternoon sun."),
    "citrus": ("bright-0", 72, 20, "Orange lilies open among sunny roses and yellow button mums in a cobalt vase. The lily buds open in stages for a changing display."),
    "daisy": ("bright-1", 39, 12, "White daisies and little golden billy balls stand on airy stems in a mason jar. A simple twine bow finishes this small bunch for a kitchen window."),
    "pop": ("bright-2", 58, 18, "Fuchsia zinnias and orange gerberas fan out from a round yellow vase. Their broad flower faces bring a splash of color to a side table."),
    "blue": ("bright-3", 79, 25, "Powder blue hydrangeas cushion ivory roses and eucalyptus in blue glass. Top up the water daily to keep the thirsty hydrangeas looking fresh."),
    "sun": ("bright-4", 59, 15, "Big sunflower faces lean over the edge of a galvanized pitcher. Slender wheat stems and light sprays of goldenrod give it the look of a field in late summer."),
    "tulip": ("bright-5", 55, 15, "Fuchsia tulips and curling green leaves gather in a clear glass vase. Each stem has space to stretch as the petals open in daylight."),
    "spray": ("sympathy-0", 185, 55, "White lilies and roses rest against long palm fronds in a standing tribute. The included easel displays the flowers facing guests at a visitation or service."),
    "wreath": ("sympathy-1", 210, 60, "Pale pink roses nest among white carnations and greenery in a full memorial circle. We include an easel for display beside the guest book or near the front of the service."),
    "basket": ("sympathy-2", 89, 25, "Lavender mums, white roses and fine filler flowers gather beneath a woven basket handle. The basket can move from a visitation to the family's home."),
    "urn": ("sympathy-3", 145, 40, "White gladiolus and blue delphinium rise in a tall fan above fern and a white urn. This front-facing piece is designed for a pedestal or the side of a chapel."),
    "casket": ("sympathy-4", 295, 85, "Red roses form a long, low casket spray edged with trailing leatherleaf fern. Designed for the immediate family, with blooms extending softly at both ends."),
    "calla": ("sympathy-5", 99, 30, "Cream calla lilies follow the curved lines of bear grass in a tall clear vase. The slender profile fits a narrow console or remembrance table."),
    "cottage": ("florist-0", 69, 20, "Lavender stock, dusty pink roses and little daisies rise at different heights from a cottage pitcher. An airy outline lets each stem show."),
    "tropic": ("florist-1", 85, 25, "Orange, coral and hot pink flowers mingle with eucalyptus in a shallow cream bowl. The brightest blooms sit just off center, with foliage spilling over the rim."),
    "white": ("florist-2", 82, 25, "A loose mix of white roses, hydrangeas and fresh greens fills a glass vase. Soft white ribbon ties together the pale blooms and darker leaves."),
    "valentine": ("florist-3", 79, 25, "Garden roses in shades of red and pink sit among ruffled carnations and trailing greens. A white vase brings out the darker petals."),
    "sunny": ("florist-4", 48, 15, "A bright sunflower peeks out of blue and white filler flowers. The small glass vase slips easily onto a crowded desk or bedside table."),
    "honey": ("florist-5", 64, 20, "Soft peach and ivory roses, sprigs of baby's breath and eucalyptus fill a white ceramic vase. The soft colors suit a quiet corner or a busy family table."),
    "meadow": ("florist2-0", 49, 15, "Blue cornflowers, small daisies and mixed field flowers stand loosely in a twine-tied jar. Fine stems rise above the flowers like a handful gathered on a walk."),
    "wine": ("florist2-1", 98, 30, "Burgundy and pink dahlias unfold in layers above a low glass compote. A sweep of greenery gives this centerpiece an off-center shape."),
    "tea": ("florist2-2", 45, 15, "A small posy of pastel spring blooms comes tucked into a pink teacup and saucer. The cup is a keepsake long after the last petal falls."),
    "mist": ("florist2-3", 75, 25, "Lavender stock stands above a soft mound of pale hydrangeas in an ivory vase. The taller stems lend height without hiding the smaller blossoms."),
    "fall": ("florist2-4", 92, 30, "Rust and amber blooms nestle against bronze leaves in a footed urn. Golden foliage arcs out at the sides to frame a fall gathering."),
    "wrap": ("florist2-5", 52, 15, "A hand-tied bunch of pink, blue, white and lemon blooms rests in a brown paper wrap. Unwrap the stems, give them a fresh cut and place them in cool water."),
    "azalea": ("extras-3", 45, 15, "A flowering pink azalea arrives in a white planter with fresh buds among the open flowers. Choose a cool spot with indirect light and keep the soil evenly moist."),
    "baby": ("extras-4", 65, 20, "Tiny waxflowers peek between pink and cream roses in a little baby carriage. The ceramic planter can hold a nursery keepsake once the blooms have faded."),
    "smile": ("extras-5", 42, 12, "Yellow mums and white daisies peek over a cheerful yellow smiley-face mug. The low arrangement fits on a small tray, and the mug is theirs to keep."),
}

# Counter recipes are staff notes. Customers see the descriptions above.
STEM_LISTS = {
    "house-0": "5 pink garden roses, 3 ivory spray roses, 2 waxflower and 3 seeded eucalyptus. Build a low dome in a 5-inch clear vase.",
    "house-1": "3 sunflowers, 5 zinnias, 4 purple stock and 3 stems of statice. Spiral, wrap in kraft paper and finish with peach ribbon.",
    "house-2": "1 variegated peace lily in a 6-inch grow pot. Fit into a lined cream planter and dress the soil with moss.",
    "house-3": "12 ivory roses, 4 stems of baby's breath and 5 eucalyptus. Arrange all around in a weighted clear vase.",
    "house-4": "6 peach roses, 3 ivory hydrangeas, 4 spray roses and 5 variegated pittosporum. Keep low in a footed bowl.",
    "house-5": "Cut 36 inches of peach satin. Tie at the narrowest point, trim the ends at an angle and secure the knot.",
    "romance-0": "12 red roses, 6 leatherleaf fern and 5 salal. Arrange in an 8-inch cylinder with a loose green collar.",
    "romance-1": "12 orange tulips. Place in a white pitcher, leaving space above the rim for stems to bend.",
    "romance-2": "5 lavender roses, 4 purple lisianthus and 3 seeded eucalyptus. Group the darker flowers to one side of a lilac vase.",
    "romance-3": "5 pink peonies, 7 ranunculus, 2 waxflower and 3 pieces of ivy. Use a low brass bowl with a pin frog.",
    "romance-4": "3 red gerberas, 4 pink spray roses, 3 hypericum and 4 pittosporum. Set into a taped grid on a red cube.",
    "romance-5": "1 white Phalaenopsis, 1 white cachepot, 1 stake and sheet moss. Clip the spike loosely below the lowest bloom.",
    "bright-0": "3 orange Asiatic lilies, 5 yellow roses, 3 yellow buttons and 4 fern. Fan into a cobalt vase.",
    "bright-1": "6 daisy mums, 5 craspedia and 2 waxflower. Stagger the heads in a pint jar and tie raffia around the neck.",
    "bright-2": "5 gerberas, 6 pink zinnias and 3 salal. Cluster the gerberas low in a yellow vase.",
    "bright-3": "3 blue hydrangeas, 5 ivory roses, 2 waxflower and 4 eucalyptus. Hydrate well before arranging in blue glass.",
    "bright-4": "5 sunflowers, 5 solidago and 7 wheat stems. Line the galvanized pitcher and angle the blooms outward.",
    "bright-5": "15 fuchsia tulips in a clear flared vase. Strip lower leaves and crisscross stems at the rim.",
    "sympathy-0": "7 white lilies, 12 white roses, 8 stock, 6 palms and 10 fern. Mount on an easel and finish with white tails.",
    "sympathy-1": "1 18-inch wreath form, 32 white carnations, 12 blush roses and 1 bunch eucalyptus. Secure to easel.",
    "sympathy-2": "6 lavender mums, 6 white roses, 4 statice, 3 baby's breath and 5 fern. Line the basket and leave handle clear.",
    "sympathy-3": "8 white gladiolus, 7 blue delphinium and 10 fern. Build a one-sided fan in a weighted white urn.",
    "sympathy-4": "30 red roses, 15 leatherleaf and 10 ruscus. Secure to a double-ended saddle with trailing greens.",
    "sympathy-5": "7 white callas, 12 blades of bear grass and 4 salal. Loop grass above the tallest bloom in a clear vase.",
    "florist-0": "5 lavender stock, 5 pink roses, 4 daisy mums and 3 waxflower. Keep a loose outline above the pitcher.",
    "florist-1": "5 coral roses, 4 orange dahlias, 3 lilies, 4 hot pink carnations and 5 eucalyptus. Group colors in a low bowl.",
    "florist-2": "6 white roses, 3 green hydrangeas, 4 white stock and 4 pittosporum. Tie white ribbon around the glass.",
    "florist-3": "5 red roses, 5 pink roses, 6 carnations and 4 salal. Spread the darker blooms through the white vase.",
    "florist-4": "1 sunflower, 3 blue delphinium, 4 daisy mums and 2 fern. Turn the sunflower forward in a bud vase.",
    "florist-5": "4 peach roses, 3 ivory roses, 3 baby's breath and 3 eucalyptus. Round the top in a cream pot.",
    "florist2-0": "5 cornflowers, 4 daisies, 3 cosmos and 3 seasonal fillers. Space stems loosely above a twine-wrapped jar.",
    "florist2-1": "4 burgundy and 3 pink dahlias, 3 smoke bush and 4 eucalyptus. Build asymmetrically in a glass compote.",
    "florist2-2": "3 ranunculus, 2 spray roses, 3 freesia and a little waxflower. Keep short and fasten cup to saucer.",
    "florist2-3": "5 lavender stock, 3 pale hydrangeas and 3 white spray roses. Arrange in a tall ribbed vase.",
    "florist2-4": "4 rust dahlias, 5 bronze mums, 4 amber roses and 6 autumn leaves. Extend foliage over both sides of urn.",
    "florist2-5": "3 pink roses, 4 white daisies, 3 blue statice, 3 yellow buttons and 4 fern. Hand-tie and wrap in kraft.",
    "extras-0": "Select the assorted 9, 16 or 25 piece box to match the size. Tie with gold ribbon and keep away from water.",
    "extras-1": "Inflate a 3, 5 or 7 balloon mix to match the size. Stagger ribbon lengths and attach a weight.",
    "extras-2": "Match the plush bear size to the ticket, tie a sage bow and secure beside the flowers for delivery.",
    "extras-3": "1 flowering pink azalea in a 6-inch pot. Nest inside a lined white planter and dress with moss.",
    "extras-4": "3 pink spray roses, 3 cream roses, 2 waxflower and 2 pittosporum. Fit a watertight liner in the carriage.",
    "extras-5": "3 yellow cushion mums, 3 daisy mums and 2 solidago. Keep low enough to show the mug handle.",
}


# The two final selections in each occasion are designer-led. Each collection
# has its own POS SKUs, since the counter catalog groups by a single category.
COLLECTIONS = {
    "Arrangements": (
        "Shop our flower counter for ready-to-display vases, table flowers and hand-tied bouquets.",
        [("blush", "Blush Garden Roses"), ("market", "Market Day Bouquet"), ("table", "Peach & Cream Centerpiece"),
         ("violet", "Lilac Lane"), ("sun", "Sunflower Pitcher"), ("blue", "Blue Porcelain"),
         ("coral", "Tulips at Brunch"), ("wine", "Blackberry Dahlia Bowl"), ("daisy", "Daisy Chain"),
         ("berry", "Cherry Red Cube"), ("cottage", "English Garden"), ("tropic", "Citrus Sunset")]),
    "Designer's Choice": (
        "Pick a palette and a size. A Bellflower designer will choose the flowers at the counter that morning.",
        [("meadow", "Wildflower Jar"), ("valentine", "Romantic Reds"), ("sunny", "Little Ray of Light"),
         ("cottage", "Cottage Pastels"), ("tropic", "Bold & Bright"), ("white", "Simply White"),
         ("honey", "Peaches & Cream"), ("wine", "Jewel Tones"), ("tea", "Teacup Posy"),
         ("mist", "Lavender Haze"), ("fall", "Warm Harvest"), ("wrap", "Market Wrap")]),
    "Sympathy and Funeral": (
        "Send comfort to the family at home or choose an easel, wreath or casket spray for the service.",
        [("spray", "Everlasting Peace Standing Spray"), ("wreath", "Circle of Remembrance Wreath"),
         ("basket", "Lavender Comfort Basket"), ("urn", "Blue Horizon Tribute"), ("casket", "Red Rose Casket Spray"),
         ("calla", "Still Waters Calla Lilies"), ("ivory", "Quiet Grace"), ("lily", "Peace Lily"),
         ("orchid", "In Loving Memory Orchid"), ("blue", "Gentle Skies"), ("white", "White Memorial Vase"),
         ("mist", "Comfort for the Family")]),
    "Love": (
        "From the first date to a lifetime together, say it with roses or a favorite color.",
        [("red", "Always Yours Roses"), ("berry", "Cherry Kiss"), ("peony", "Head Over Heels"),
         ("tulip", "First Date Tulips"), ("blush", "Sweetheart Garden"), ("violet", "Enchanted Evening"),
         ("wine", "Moonlit Dinner"), ("coral", "Sunday Morning Together"), ("table", "Table for Two"),
         ("wrap", "A Little Crush"), ("valentine", "Love Letter"), ("honey", "Soft Romance")]),
    "Just Because": (
        "Surprise someone on an ordinary afternoon with a jar of daisies, a bright bouquet or a little keepsake.",
        [("smile", "Made You Smile"), ("meadow", "A Walk in the Meadow"), ("tulip", "Tuesday Tulips"),
         ("daisy", "Fresh Picked Daisies"), ("market", "On My Way Home"), ("sun", "Porch Swing"),
         ("coral", "Morning Coffee"), ("berry", "Cherry on Top"), ("pop", "Color Outside the Lines"),
         ("azalea", "Windowsill Azalea"), ("sunny", "Pocket Sunshine"), ("wrap", "A Happy Surprise")]),
    "Thinking of You": (
        "Let someone know they are on your mind with gentle colors and flowers for the bedside or the kitchen.",
        [("tea", "Tea with a Friend"), ("blue", "Across the Miles"), ("blush", "A Note in Pink"),
         ("cottage", "Missing You"), ("honey", "Warm Thoughts"), ("daisy", "Hello from Home"),
         ("lily", "Rooted in Friendship"), ("violet", "Lavender Letter"), ("sunny", "Here for You"),
         ("orchid", "Quiet Company"), ("mist", "Close in Thought"), ("meadow", "From My Garden")]),
    "Get Well": (
        "Choose a compact bouquet for a bedside table or cheerful flowers to welcome someone home.",
        [("sunny", "A Brighter Tomorrow"), ("smile", "Get Well Soon Mug"), ("pop", "A Burst of Color"),
         ("tea", "Cup of Cheer"), ("daisy", "One Day at a Time"), ("tulip", "Back on Your Feet"),
         ("blue", "Blue Skies Ahead"), ("coral", "Fresh Start Pitcher"), ("market", "Heading Home"),
         ("berry", "Sending Strength"), ("honey", "Rest & Recover"), ("meadow", "Sunny Wishes")]),
    "Birthday": (
        "Celebrate another trip around the sun. Add balloons or a box of chocolates to the birthday delivery.",
        [("pop", "Birthday Confetti"), ("citrus", "Make a Wish"), ("berry", "Birthday Berry Blast"),
         ("tulip", "Pink Party Tulips"), ("smile", "Happy Birthday Mug"), ("sun", "Another Trip Around the Sun"),
         ("peony", "Pink Frosting"), ("violet", "Birthday Royalty"), ("wine", "Birthday Dinner Dahlias"),
         ("market", "Birthday Flower Wrap"), ("tropic", "Surprise Party"), ("tea", "Birthday Tea")]),
    "Anniversary": (
        "Mark the years with a dinner centerpiece, long-stem roses or flowers inspired by a wedding bouquet.",
        [("peony", "Blushing Bride"), ("red", "Years of Love"), ("calla", "Forever Callas"),
         ("table", "Our Wedding Day"), ("orchid", "Silver Anniversary Orchid"), ("ivory", "Vows in Ivory"),
         ("berry", "Ruby Anniversary"), ("wine", "A Toast to Us"), ("violet", "Dancing at Dusk"),
         ("blush", "Still Sweethearts"), ("valentine", "My One and Only"), ("white", "Wedding Memories")]),
    "Thank You": (
        "Thank a host, a teacher, a neighbor or the whole team with flowers they can enjoy at work or at home.",
        [("sun", "Golden Thanks"), ("tea", "Thank You for Your Time"), ("citrus", "Above and Beyond"),
         ("orchid", "With Appreciation"), ("coral", "Grateful Heart"), ("table", "For the Host"),
         ("daisy", "Thanks a Bunch"), ("blue", "A Kind Gesture"), ("azalea", "Growing Gratitude"),
         ("market", "Helping Hands"), ("wrap", "Many Thanks"), ("cottage", "A Garden of Gratitude")]),
    "New Baby": (
        "Welcome a little one with soft pastels, bright sunflowers or a keepsake for the nursery.",
        [("baby", "Welcome Little One"), ("blue", "Baby Blue Skies"), ("blush", "Tiny Pink Toes"),
         ("tea", "Sweet Pea Teacup"), ("sunny", "Little Sunshine"), ("daisy", "Bundle of Daisies"),
         ("peony", "Cotton Candy Clouds"), ("honey", "Honeybee Baby"), ("mist", "Lavender Lullaby"),
         ("white", "First Snow White"), ("cottage", "Cradle Garden"), ("meadow", "Little Wildflower")]),
    "Congratulations": (
        "Celebrate graduations, promotions, new homes and big news with a bright gift for the occasion.",
        [("citrus", "You Did It"), ("pop", "Standing Ovation"), ("orchid", "Corner Office Orchid"),
         ("market", "Graduation Bouquet"), ("wine", "Raise a Glass"), ("sun", "Bright Future"),
         ("berry", "Hip Hip Hooray"), ("tulip", "New Beginnings"), ("blue", "Keys to the House"),
         ("violet", "Take a Bow"), ("tropic", "Big News"), ("wrap", "Stage Door Flowers")]),
    "I'm Sorry": (
        "Send a simple gesture with space on the card for a few heartfelt words.",
        [("violet", "With Sincerity"), ("ivory", "A Peace Offering"), ("blush", "From My Heart"),
         ("daisy", "A Simple Sorry"), ("coral", "Start Again"), ("blue", "Clear Skies"),
         ("red", "My Heart Is Yours"), ("lily", "A Fresh Leaf"), ("peony", "Softly Spoken"),
         ("calla", "Open Heart"), ("white", "A New Page"), ("honey", "Making Amends")]),
    "Seasonal Favorites": (
        "Explore the changing flower market, from spring tulips and summer sunflowers to autumn dahlias and winter whites.",
        [("coral", "First Day of Spring"), ("peony", "May Garden"), ("meadow", "June Wildflowers"),
         ("sun", "Midsummer Pitcher"), ("market", "Farmstand Saturday"), ("wine", "September Dahlias"),
         ("fall", "Harvest Supper"), ("berry", "Winter Berry"), ("ivory", "First Frost"),
         ("table", "Holiday Gathering"), ("wrap", "This Week's Flowers"), ("mist", "Cool Season Vase")]),
    "Plants and Gifts": (
        "Find a living plant or a gift with a keepsake container. You can also send sweets, a bear or balloons.",
        [("azalea", "Blooming Pink Azalea"), ("orchid", "White Butterfly Orchid"), ("lily", "Peace Lily Planter"),
         ("smile", "Happy Face Flower Mug"), ("tea", "Garden Teacup"), ("baby", "Baby Carriage Keepsake"),
         ("coral", "Farmhouse Tulip Pitcher"), ("sun", "Country Tin Pitcher"), ("daisy", "Little Jar of Joy"),
         ("violet", "Vintage Lilac Vase"), ("cottage", "Keepsake Pitcher"), ("tropic", "Colorful Ceramic Bowl")]),
}

EXTRAS = {
    "CHOCOLATES": ("Box of Chocolates", "extras-0", 16, 8, "An assorted box of chocolate truffles tied with ribbon. Choose Standard for nine pieces, Deluxe for sixteen or Premium for twenty-five."),
    "BALLOONS": ("Celebration Balloons", "extras-1", 12, 6, "A weighted bundle of colorful helium balloons on curling ribbons. Standard includes three balloons, Deluxe five and Premium seven."),
    "BEAR": ("Stuffed Teddy Bear", "extras-2", 18, 10, "A soft honey-brown stuffed animal with a green bow. Choose a small Standard bear, a medium Deluxe bear or a large Premium bear."),
    "ADDON": ("Satin Bow", "house-5", 10, 5, "Our florists hand-tie peach satin ribbon around the vase or flower wrap. Standard is a simple bow, Deluxe adds long tails and Premium adds a second layer."),
}

# Keep the original ticket references intact when upgrading the training catalog.
PRACTICE = {
    "Blush Garden Roses": ("ROSE", "roses"), "Market Day Bouquet": ("BOUQUET", "bouquet"),
    "Peace Lily": ("PLANT", "peace-lily"), "Quiet Grace": ("SYMPATHY", "sympathy"),
    "Peach & Cream Centerpiece": ("CENTERPIECE", "centerpiece"),
}


def populate(db, photo):
    collections, products = [], []

    def add(code, title, asset, price, step, caption, *, slug="", designer=False, plant=False, addon=False, featured=False):
        sku = "DEMO-" + code
        description = caption
        if designer:
            description = ("Our designer picks the freshest stems in this palette. The photo is one example. "
                           + caption + " The exact flowers and container will vary with the market.")
        if not addon:
            description += (" Standard includes the pictured pot size. Deluxe features a larger plant and Premium a full, mature specimen in a larger planter."
                            if plant else " Standard matches the size shown. Deluxe fills out the design with extra stems. Premium adds more focal blooms and a wider spread.")
        db.execute("""INSERT INTO catalog(sku,name,price,cost,category,recipe) VALUES (?,?,?,?,?,?)
                      ON CONFLICT(sku) DO UPDATE SET name=excluded.name, category=excluded.category,
                        price=excluded.price, recipe=excluded.recipe""",
                   (sku, title, price, round(price * .4, 2), category, STEM_LISTS[asset]))
        sizes = [dict(name=name, price=f"{price + n * step}.00", pictured=n == 0)
                 for n, name in enumerate(("Standard", "Deluxe", "Premium"))]
        products.append(dict(sku=sku, slug=slug, title=title, collection=category, category_ids=[identity],
                             photo=photo(f"src/demo-photos/{asset}.webp"), photo_alt=caption.split(". ")[0], sizes=sizes,
                             description=description, availability="available", checkout_addon=addon,
                             addon_group="" if addon else "Add something extra", featured=featured))

    for category, (intro, selections) in COLLECTIONS.items():
        identity = category.lower().replace("'", "").replace(" ", "-")
        cover = len(products)
        for index, (recipe, title) in enumerate(selections):
            designer = category == "Designer's Choice" or index >= len(selections) - 2
            if designer:
                title = "Designer's Choice · " + title
            code, slug = PRACTICE.get(title, (f"{identity.upper()}-{index+1:02d}", ""))
            add(code, title, *RECIPES[recipe], slug=slug, designer=designer, featured=index == 0,
                plant=recipe in {"azalea", "lily", "orchid"})
        collections.append(dict(id=identity, name=category, slug=identity, description=intro,
                                photo=products[cover]["photo"], photo_alt=products[cover]["title"]))
        if category == "Plants and Gifts":
            for code, extra in EXTRAS.items():
                add(code, *extra, addon=True)
    db.execute("""UPDATE order_items SET (name,category,recipe)=(SELECT name,category,recipe FROM catalog WHERE sku=order_items.sku)
                  WHERE sku IN (SELECT sku FROM catalog)""")
    return dict(collections=collections, products=products,
                addon_groups=[dict(name="Add something extra", addon_skus="\n".join("DEMO-" + key for key in EXTRAS))])
