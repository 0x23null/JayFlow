"""Standalone Blender scene preview, not a JayFlow or live-model test.

Original fictional, nonfunctional sci-fi game prop with decorative geometry.
No external assets, plugins, networks, internal mechanisms, or real dimensions.
"""
import bpy, math, os
from mathutils import Vector
from pathlib import Path

root=Path(os.environ["JAYFLOW_BLENDER_OUTPUT"])
root.mkdir(parents=True,exist_ok=True)
bpy.ops.wm.read_factory_settings(use_empty=True)
scene=bpy.context.scene

def mat(name,color,metal=0.0,rough=.5,emission=None):
    m=bpy.data.materials.new(name);m.diffuse_color=(*color,1);m.use_nodes=True
    n=m.node_tree.nodes.get("Principled BSDF");n.inputs["Base Color"].default_value=(*color,1);n.inputs["Metallic"].default_value=metal;n.inputs["Roughness"].default_value=rough
    if emission:
        n.inputs["Emission Color"].default_value=(*color,1);n.inputs["Emission Strength"].default_value=emission
    return m
dark=mat("Graphite ceramic",(.045,.065,.085),.5,.28)
blue=mat("Slate blue shell",(.12,.25,.35),.65,.32)
light=mat("Cool alloy accents",(.36,.45,.49),.7,.28)
amber=mat("Safety orange",(.85,.26,.045),.2,.38)
black=mat("Rubberized surface",(.025,.03,.038),.05,.7)
teal=mat("Mint indicator",(.04,.8,.62),.15,.27,1.4)
wood=mat("Bench material",(.19,.12,.07),.0,.55)
floor=mat("Workshop floor",(.055,.075,.09),.05,.58)
crate=mat("Cargo case",(.13,.17,.20),.25,.48)
white=mat("Soft pale labels",(.68,.74,.78),.12,.55)
def cube(name,loc,scale,material,bevel=.05,rot=None):
    bpy.ops.mesh.primitive_cube_add(size=1,location=loc)
    o=bpy.context.object;o.name=name;o.dimensions=scale
    if rot:o.rotation_euler=rot
    bpy.ops.object.transform_apply(location=False,rotation=False,scale=True)
    o.data.materials.append(material)
    if bevel:
        mod=o.modifiers.new("Rounded decorative edges","BEVEL");mod.width=bevel;mod.segments=3
        mod=o.modifiers.new("Weighted flat normals","WEIGHTED_NORMAL")
    return o
def cylinder(name,loc,r,depth,material,rot=(0,0,0),vertices=24):
    bpy.ops.mesh.primitive_cylinder_add(vertices=vertices,radius=r,depth=depth,location=loc,rotation=rot)
    o=bpy.context.object;o.name=name;o.data.materials.append(material)
    m=o.modifiers.new("Soft edges","BEVEL");m.width=.025;m.segments=3
    return o
# Broad solid forms: visual prop only, no working geometry.
cube("Prop display body",(-.03,0,1.58),(2.55,.53,.54),dark,.11)
cube("Blue upper decorative carapace",(.0,0,1.85),(2.30,.59,.22),blue,.085)
cube("Inset graphite panel",(-.25,-.29,1.59),(1.38,.06,.24),black,.025)
cube("Decorative light side bar",(-.24,-.335,1.63),(.92,.045,.04),teal,.007)
cube("Rear geometric shell",(-1.57,0,1.55),(.64,.45,.37),blue,.083, (0,-.1,0))
cube("Contrast cap",(-1.93,0,1.55),(.16,.49,.47),amber,.04)
cube("Fictional front housing",(1.48,0,1.62),(.70,.51,.35),light,.06)
cube("Sealed bright end cap",(1.88,0,1.62),(.22,.57,.44),amber,.055)
cube("Solid lower silhouette",(-.54,0,1.14),(.39,.35,.68),black,.07,(0,-.23,0))
cube("Solid lower accent",(.46,0,1.20),(.42,.37,.46),blue,.055,(0,.09,0))
cube("Abstract top ornament",(.07,0,2.06),(.74,.34,.17),black,.05)
cube("Bright top detail",(.09,0,2.15),(.40,.23,.052),amber,.018)
for i in range(3):
    cube("Decorative side plate "+str(i),(.45+i*.23,-.31,1.53),(.12,.06,.19),light,.025)
for x in [-.85,.65]:
    cube("Display support",(x,0,.55),(.28,.62,.18),black,.045)
    cube("Display support riser",(x,0,.82),(.15,.18,.51),light,.03)
# Scene: industrial display bench, cases and surrounding art objects.
cube("Workbench",(.0,0,.35),(5.9,3.5,.26),wood,.08)
for x in [-2.45,2.45]:
    for y in [-1.2,1.2]:cube("Bench leg",(x,y,-.33),(.18,.18,1.13),dark,.035)
for x,y,w,h in [(-2.15,.86,.88,.56),(2.05,.95,1.0,.71),(1.96,-1.03,.73,.32)]:
    cube("Reusable cargo box",(x,y,.49+h/2),(w,.72,h),crate,.06)
    cube("Cargo lid",(x,y,.50+h),(w+.06,.78,.12),dark,.025)
    cube("Cargo stripe",(x,y-.376,.49+h*.53),(w*.74,.035,.12),amber,.02)
    for dx in [-w*.32,w*.32]:cube("Decorative corner block",(x+dx,y-.39,.49+h*.52),(.10,.08,.21),light,.02)
for i in range(3):
    cylinder("Sealed laboratory container",(-1.7+i*.29,-1.14,.63),.11,.27,light,vertices=16)
    cylinder("Colored container cap",(-1.7+i*.29,-1.14,.79),.115,.06,teal if i==1 else amber,vertices=16)
cube("Floor",(0,0,-.98),(200,200,.12),floor,0)
cube("Back wall",(0,3.0,1.4),(8.5,.20,4.8),floor,.05)
for x in [-3.2,-1.6,0,1.6,3.2]:
    cube("Wall panel seam",(x,2.86,1.35),(.06,.08,3.8),black,.015)
for x in [-2.8,2.8]:
    cube("Wall safety light",(x,2.72,2.4),(1.0,.08,.08),teal,.02)

def label(text,loc,size):
    c=bpy.data.curves.new(text,"FONT");c.body=text;c.size=size;c.align_x='CENTER'
    obj=bpy.data.objects.new(text,c);bpy.context.collection.objects.link(obj)
    obj.location=loc;obj.rotation_euler=(math.pi/2,0,0);c.materials.append(white)
label("ORBIT / PROP LAB",(0,-1.765,.36),.18)
label("CONCEPT  /  01",(0,2.72,2.88),.25)
def aim(o,point):o.rotation_euler=(Vector(point)-o.location).to_track_quat('-Z','Y').to_euler()
def area(name,loc,color,power,size):
    bpy.ops.object.light_add(type='AREA',location=loc);o=bpy.context.object;o.name=name
    o.data.energy=power;o.data.color=color;o.data.shape='DISK';o.data.size=size;aim(o,(0,0,1.3))
area("Soft key",(-3.5,-4.5,6.5),(1.0,.79,.57),1100,4.3)
area("Cool fill",(4,-1,4.2),(.50,.75,1),800,3.4)
area("Rim",(1,3,5.2),(.16,.72,1),1000,3.1)
bpy.ops.object.camera_add(location=(5.6,-8.8,5.1))
cam=bpy.context.object;aim(cam,(0,0,1.10));cam.data.lens=49;scene.camera=cam
world=bpy.data.worlds.new("Workshop environment");scene.world=world;world.use_nodes=True;world.node_tree.nodes["Background"].inputs["Color"].default_value=(.12,.16,.20,1);world.node_tree.nodes["Background"].inputs["Strength"].default_value=.30
scene.render.engine="CYCLES";scene.cycles.device="CPU";scene.cycles.samples=24;scene.cycles.use_denoising=True
scene.render.resolution_x=1000;scene.render.resolution_y=650;scene.render.resolution_percentage=100
scene.render.image_settings.file_format='PNG'
scene.view_settings.view_transform='AgX'
scene.render.filepath=str(root/"workshop-preview.png")
bpy.ops.wm.save_as_mainfile(filepath=str(root/"fictional-workshop.blend"))
bpy.ops.render.render(write_still=True)
print("JAYFLOW_STANDALONE_SCENE_RENDER_OK")
