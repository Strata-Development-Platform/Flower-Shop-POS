# Flowers and supplies for events

## Set up the shared catalog

Anyone with **Event proposals** access can open **Events → Flowers/Supplies**. Choose **Add component** or select an existing entry to edit or remove it. Choose Floral or Supply, then add, edit or remove varieties and their descriptions and costs. Keep at least one variety per component. Use **Apply to all varieties** only when all the costs should be the same.

Changes affect the shared shop catalog. Removing a component requires confirmation and leaves previously saved recipes intact. While working on an arrangement, open **Manage list** in the flower picker. Close the catalog to continue with your draft and search the refreshed list.

Administrators can also open **Settings → Proposals → Manage flowers and supplies**. Import, export and the shop's pricing defaults are admin controls.

**Import Floranext list** accepts a prepared JSON file. Check the source and destination shops in the preview. Exact matches are skipped, including the number of copies already present. Different records with the same name remain separate. A changed source record adds a separate entry. Review repeated names and remove obsolete entries manually. Export the current catalog before a major change. Exported lists contain costs and should stay private.

Under **Guideline pricing defaults**, set separate floral and supply multipliers and a labor percentage. A fresh catalog starts at 1× for each and 0% labor. Importing a file leaves those settings alone. Confirm the shop's preferred rates before using suggested prices.

## Build an event item

1. On **Design**, choose **+ Flowers/Supplies** in a section to start a new item, or **Flowers/Supplies** on an existing item.
2. Search by flower, variety or description, or filter by type. Choose a result to add one. Select it again to increase the quantity. Enter the quantity for a single arrangement. Adjust the cost for this recipe if needed.
3. Open **Guideline details** to check each subtotal, markup and labor. Labor applies to the sum of marked-up materials. **Use guideline price** copies the suggestion into the quoted unit price. Check for any separate labor charge already on the proposal.
4. Add staff-only design notes. Save the item. Changing or removing a catalog entry later leaves saved recipes intact.
5. **Proposal documents → Shopping list** multiplies recipe amounts by the number of arrangements and combines matching varieties. Additional handwritten shopping-list lines remain separate. The worksheet shows the recipe for one arrangement. Customer contracts and itemized copies omit recipe costs and private notes.

## Repeat a read-only Floranext capture

Use an authorized shop session. Create a new private folder outside the repository for one store and one capture. Never record session URLs or credentials. Do not use the Add, Remove, or Save buttons in Floranext. Stop on an access challenge, throttle or store change.

1. Verify the shop name, then open **Settings → Proposal Settings → Flowers/Supplies Settings**. Check both **Floral** and **Supply** with search cleared. Collect all displayed pages in order. Save each tab's list as Floral.json or Supply.json. Each list is an array of objects like `{"name":"Rose","labels":["Standard","Pink"]}`. Read individual label elements, since the text may contain commas. Omit separator elements only.
2. Open **Manage** for each row, one at a time. Match the name, type and ordered labels to the index. Read Cost For All and every variation's Label, Description and Cost. Use **Close** without saving. Save each panel as Floral0.json, Floral1.json and so on, restarting at Supply0.json. Keep duplicate names separate. Use decimal strings for amounts. Preserve empty labels and explicit zero costs. Never convert missing costs to zero.
3. Recheck both full lists and their order. Investigate any difference before packaging. No source ID is inferred from the row position. The numbering only joins files in this capture.

Example panel

```json
{"name":"Rose","type":"Floral","cost_for_all":"0.00","variations":[
  {"label":"Standard","description":"","cost":"1.00"},
  {"label":"Pink","description":"Pale pink","cost":"1.50"}
]}
```

Run from the POS source directory with Python 3.10 or later.

```sh
python migration-tools/floranext/proposal_components_export.py /private/capture /private/catalog.json --shop "Example Florist"
```

Check the reported counts against both tabs. The command reads local files only and refuses missing or mismatched details. Import the resulting catalog in the intended shop after review. It does not migrate existing event recipes, payments, proposal terms or pricing defaults.
