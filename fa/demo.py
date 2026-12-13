from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "assets"

def make_demo():
    def image(id_, name, depth, scale=1.0):
        return dict(id=id_, name=name, kind="image", path=str(ASSETS / (id_+".png")),
                    visible=True,opacity=1., depth=depth,x=0.,y=0.,scale=scale)
    return dict(version=1,title="Stormglass Station",duration=10,fps=30,camera=.8,layers=[
        image("city","Flooded City",.04,1.12),
        image("train","Platform & Train",.3,1.15),
        dict(id="title",name="Stormglass Title",kind="text",text="S T O R M G L A S S",
             visible=True,opacity=1.,depth=.45,x=0.,y=-.19,scale=1.),
        image("truss","Steel Truss",.75,1.22),
        image("rain","Rain on Glass",.94,1.22)])
